"""138：装到一半的盒子别人接着装、插上来先认盒子、安装包标最新、拆回判断、回退。

只在显式指定的本机审计库运行；装机用例都在一个不提交的事务里做完再整体回滚，MQTT 服务器是假的。
"""
# ruff: noqa: F401,F811

import base64
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import AT, collection_scene
from test_ed2_onboarding_postgres import (
    BOX_HELLO,
    BOXES,
    Broker,
    hardware_scene,
    multi_bus_scene,
    python,
    register,
)
from test_ed2_onboarding_postgres import scene as onboarding_scene
from test_gateway_hardware_130_postgres import NEXT, SameTransaction, as_admin, assert_reason, run_file
from test_gateway_retire_postgres import _retire
from test_pond_maps_postgres import isolated_scene, maps_scene

from huahai_iot.gateway_onboarding_service import (
    OnboardingProofReceiver,
    OnboardingWorker,
    cleanup_onboarding,
)
from huahai_iot_admin.gateway_onboarding import Probe
from huahai_iot_farm import collection_models as m
from huahai_iot_farm import collection_service as service

UP = NEXT / "138_gateway_install_restart.sql"
DOWN = NEXT / "rollback/138_gateway_install_restart_down.sql"
REGISTERED = {"state": "REGISTERED"}
MODEL = "ED1-V2"


class RotatingBroker(Broker):
    """换凭据时真服务器先删旧账号再建新的。"""

    def request(self, command, *, username=None, **args):
        if command == "deleteClient":
            return self.clients.pop(username) and {}
        return super().request(command, username=username, **args)


def member(s, name, unit, *codes):
    """只管一口塘、只有列出来的功能权限的同公司账号。"""
    actor, business = str(uuid4()), str(uuid4())
    c = s.conn
    c.execute(
        "INSERT INTO iam.admin_users(user_id,login_name,display_name,password_hash,status,mfa_status) "
        "VALUES(%s,%s,%s,'$argon2id$synthetic-only','ACTIVE','NOT_ENROLLED')",
        (actor, "r138-" + actor, name),
    )
    c.execute(
        "INSERT INTO iam.user_organization_scopes(user_id,organization_id) VALUES(%s,%s)",
        (actor, s.ids["org"]),
    )
    c.execute(
        "INSERT INTO farm.business_users(user_id,display_name,linked_admin_user_id) VALUES(%s,%s,%s)",
        (business, name, actor),
    )
    membership = c.execute(
        "INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode) "
        "VALUES(%s,%s,'FARMER','SCOPED') RETURNING membership_id",
        (s.ids["org"], business),
    ).fetchone()[0]
    c.execute(
        "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by) VALUES(%s,%s,%s,%s)",
        (s.ids["org"], membership, unit, s.ids["user"]),
    )
    grants = [
        {"permission_code": code, "allowed": code in codes}
        for code in ("gateway:read", "gateway:create", "gateway:update")
    ]
    c.execute(
        "INSERT INTO iam.function_permission_sets(user_id,organization_id,grants,updated_by) "
        "VALUES(%s,%s,%s,%s)",
        (actor, s.ids["org"], Jsonb(grants), actor),
    )
    return actor


@pytest.fixture
def scene(onboarding_scene):
    s = onboarding_scene
    s.provisioner.broker = RotatingBroker()
    s.first = member(s, "甲", s.ids["ua"], "gateway:create")
    s.second = member(s, "乙", s.ids["ua"], "gateway:create")
    s.outsider = member(s, "丙", s.ids["ub"], "gateway:create")
    s.reader = member(s, "丁", s.ids["ua"], "gateway:read")
    s.uid = uuid4().hex[:12]

    def acting(user):
        # 线上一次请求一个事务；这里几个人共用一个事务，只能换掉事务里记的操作人
        s.conn.execute("SET LOCAL session_replication_role=replica")
        s.conn.execute(
            "UPDATE iam.request_capabilities SET actor_id=%s WHERE transaction_id=txid_current()", (user,)
        )
        s.conn.execute("SET LOCAL session_replication_role=origin")

    s.acting = acting
    return s


def start(s, user, unit="ua", station="a"):
    s.acting(user)
    return s.onboardings.create_for_pond(
        s.ids[station], s.ids[unit], "东边盒子", "塘头", None, secrets.token_hex(32), str(uuid4())
    )


def step(s, state, operation, **body):
    return as_admin(
        s,
        "SELECT admin_rpc.gateway_initial_onboarding_mutate(%s,%s,%s,%s,%s,%s)",
        (state["id"], state["version"], operation, Jsonb(body), secrets.token_hex(32), str(uuid4())),
    )


def detect(s, state, uid=None, previous=None):
    firmware, _, _, uname, _ = BOXES[MODEL]
    probe = Probe(
        expected_version=state["version"], hardware=MODEL, vendor_firmware=firmware, uname_machine=uname,
        uid=uid or s.uid, free_bytes=1572864, existing_identity=previous is not None, previous_session_id=previous,
    )  # fmt: skip
    return step(s, state, "probe", **probe.model_dump(mode="json", exclude={"expected_version"}))


def reload(s, state):
    return as_admin(s, "SELECT admin_rpc.gateway_initial_onboarding_get(%s)", (state["id"],))


def install(s, state, bundle):
    """准备 → 开通账号 → 等盒子装机。"""
    state = step(s, state, "prepare", bundle_id=bundle)
    assert state["phase"] == "PROVISIONING"
    assert s.provisioner.process_once()["status"] == "APPLIED"
    worker = OnboardingWorker(s.worker, control_directory=s.tmp / "keys")
    assert worker.process_once() == {"session_id": state["id"], "phase": "INSTALL_READY"}
    return reload(s, state)


def deliver(s, state, folder):
    token = secrets.token_urlsafe(32)
    state = step(s, state, "delivery", delivery_token=token)
    delivered = s.delivery.deliver(state["id"], token)
    box = s.tmp / folder
    for item in delivered["files"]:
        path = box / item["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(item["body_b64"]))
    (box / "device_config.py").write_bytes(base64.b64decode(delivered["device_config_b64"]))
    return step(s, state, "installation-report", success=True), box


def online(s, state, box):
    topic, hello = json.loads(python("-I", "-c", BOX_HELLO, box))
    accepted = OnboardingProofReceiver(s.worker, control_directory=s.tmp / "keys").handle_hello(topic, hello)
    return accepted, reload(s, state)["phase"]


def cleanup(s):
    with SameTransaction(s.conn, "huahai_mqtt_provisioner") as conn:
        return cleanup_onboarding(conn, s.provisioner.broker)


def expire(s, state):
    s.conn.execute(
        "UPDATE iot.gateway_onboardings SET expires_at=now()-interval '1 minute',next_attempt_at=now() WHERE id=%s",
        (state["id"],),
    )
    OnboardingWorker(s.worker, control_directory=s.tmp / "keys").process_once()


def restart(s, user, state, key=None, unit="ua", name="东边盒子"):
    s.acting(user)
    return s.onboardings.restart(
        state["id"], s.ids[unit], name, "塘尾", key or secrets.token_hex(32), str(uuid4())
    )


def lookup(s, user, uid=None, session=None, unit="ua", has_identity=False):
    s.acting(user)
    return s.onboardings.lookup(s.ids[unit], uid or s.uid, session, has_identity, str(uuid4()))


def half_installed(s, monkeypatch):
    """甲装到“等盒子装机”，凭据已经发出来了。"""
    bundle, _ = register(s, MODEL, monkeypatch)
    state = install(s, detect(s, start(s, s.first)), bundle)
    return bundle, deliver(s, state, "box-first")


def client_of(s, gateway):
    name = s.conn.execute(
        "SELECT username FROM iot.mqtt_identities WHERE gateway_id=%s", (gateway,)
    ).fetchone()
    return s.provisioner.broker.clients[name[0]]


def identity(s, gateway):
    return s.conn.execute(
        "SELECT credential_version,status,sync_status FROM iot.mqtt_identities WHERE gateway_id=%s",
        (gateway,),
    ).fetchone()


def test_second_person_restarts_an_expired_install_and_reaches_ready(scene, monkeypatch):
    s = scene
    bundle, (old, old_box) = half_installed(s, monkeypatch)
    gateway = old["gateway_id"]
    old_password = client_of(s, gateway)["password"]
    assert identity(s, gateway) == (1, "ACTIVE", "SYNCED")

    # 没过期：乙接不了
    assert_reason(s, lambda: restart(s, s.second, old), "ONBOARDING_ALREADY_STARTED")
    expire(s, old)
    # 到期了但收尾没做完：旧凭据可能还能用，仍接不了
    assert_reason(s, lambda: restart(s, s.second, old), "ONBOARDING_ALREADY_STARTED")
    assert cleanup(s)["phase"] == "CLOSED"
    assert client_of(s, gateway)["disabled"] is True and identity(s, gateway)[1] == "REVOKED"
    assert lookup(s, s.second)["state"] == "RESTARTABLE"

    key = secrets.token_hex(32)
    new = restart(s, s.second, old, key)
    assert new["id"] != old["id"] and new["gateway_id"] == gateway and new["phase"] == "DRAFT"
    assert new["initial_access"] is True and new["unit_id"] == s.ids["ua"]
    assert restart(s, s.second, old, key)["id"] == new["id"]  # 同一请求重放
    assert_reason(s, lambda: restart(s, s.second, old, key, name="改了名"), "IDEMPOTENCY_CONFLICT")
    epochs = s.conn.execute(
        "SELECT control_epoch,install_nonce FROM iot.gateway_onboardings WHERE gateway_id=%s ORDER BY control_epoch",
        (gateway,),
    ).fetchall()
    assert [row[0] for row in epochs] == [1, 2] and epochs[0][1] != epochs[1][1]

    # 换一台盒子来接不行；同一台（盒子上写着甲那次的会话）可以
    assert_reason(s, lambda: detect(s, new, uid=uuid4().hex[:12]), "ONBOARDING_DEVICE_NOT_COMPATIBLE")
    state = install(s, detect(s, new, previous=old["id"]), bundle)
    client = client_of(s, gateway)
    assert identity(s, gateway) == (2, "ACTIVE", "SYNCED")
    assert client["disabled"] is False and client["password"] != old_password
    state, new_box = deliver(s, state, "box-second")
    assert online(s, state, old_box) == (False, "WAITING_DEVICE")  # 甲那份程序带的证明不再有效
    assert online(s, state, new_box) == (True, "READY")
    s.acting(s.second)
    assert [row["id"] for row in s.onboardings.list_for_pond(s.ids["a"], s.ids["ua"], True)] == [new["id"]]

    # 上线过：谁都不能重开，平台管理员也不行
    for user in (s.first, s.second, s.actor):
        for session in (old, new):
            assert_reason(
                s, lambda user=user, session=session: restart(s, user, session), "ONBOARDING_EXISTING_GATEWAY"
            )
    assert lookup(s, s.first) == {
        "state": "INSTALLED", "gateway_id": gateway, "name": "东边盒子", "place": place(s)
    }  # fmt: skip


def place(s, unit="ua"):
    return s.conn.execute(
        "SELECT b.name||' · '||u.name FROM farm.production_units u JOIN iot.stations b USING(station_id) "
        "WHERE unit_id=%s",
        (s.ids[unit],),
    ).fetchone()[0]


def test_cancel_must_finish_cleanup_and_scope_is_checked(scene, monkeypatch):
    s = scene
    _, (old, _) = half_installed(s, monkeypatch)
    old = step(s, old, "cancel")
    assert old["phase"] == "CANCEL_PENDING"
    assert_reason(s, lambda: restart(s, s.second, old), "ONBOARDING_ALREADY_STARTED")
    assert cleanup(s)["phase"] == "CLOSED"
    # 别的塘范围的人，不管报哪口塘都看不到；没有“加盒子”的不行；塘报错了也不行
    for unit in ("ua", "ub"):
        assert_reason(s, lambda unit=unit: restart(s, s.outsider, old, unit=unit), "RESOURCE_NOT_FOUND")
    assert_reason(s, lambda: restart(s, s.actor, old, unit="ub"), "RESOURCE_NOT_FOUND")
    assert_reason(s, lambda: restart(s, s.actor, {"id": str(uuid4())}), "RESOURCE_NOT_FOUND")
    assert_reason(s, lambda: restart(s, s.reader, old), "(RESOURCE_NOT_FOUND|FUNCTION_FORBIDDEN)")
    # 平台停用过的盒子不能重开
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "UPDATE iot.gateways SET auth_status='QUARANTINED' WHERE gateway_id=%s", (old["gateway_id"],)
    )
    s.conn.execute("SET LOCAL session_replication_role=origin")
    assert_reason(s, lambda: restart(s, s.second, old), "ONBOARDING_EXISTING_GATEWAY")
    assert lookup(s, s.second) == REGISTERED


def test_early_cancelled_restart_keeps_the_revoked_credential_usable_as_prior(scene, monkeypatch):
    s = scene
    bundle, (old, _) = half_installed(s, monkeypatch)
    step(s, old, "cancel")
    cleanup(s)
    early = step(s, restart(s, s.second, old), "cancel")  # 乙还没换凭据就取消了
    cleanup(s)
    again = restart(s, s.first, early)  # 甲再接回去
    state = install(s, detect(s, again, previous=old["id"]), bundle)
    assert identity(s, state["gateway_id"]) == (2, "ACTIVE", "SYNCED")
    s.acting(s.second)
    assert s.onboardings.list_for_pond(s.ids["a"], s.ids["ua"], True) == []


def test_draft_without_credential_can_be_restarted(scene, monkeypatch):
    s = scene
    bundle, _ = register(s, MODEL, monkeypatch)
    old = step(s, start(s, s.first), "cancel")
    cleanup(s)
    state = install(s, detect(s, restart(s, s.second, old)), bundle)
    assert identity(s, state["gateway_id"])[0] == 1


def test_others_list_has_exactly_five_fields(scene):
    s = scene
    state = detect(s, start(s, s.first))

    def others(user):
        s.acting(user)
        return s.onboardings.list_others(s.ids["a"], s.ids["ua"])

    (row,) = others(s.second)
    assert set(row) == {"actor_name", "display_name", "phase", "expires_at", "restartable"}
    assert (row["actor_name"], row["display_name"], row["phase"], row["restartable"]) == (
        "甲", "东边盒子", "DETECTED", False,
    )  # fmt: skip
    assert others(s.first) == []
    s.acting(s.second)
    assert s.onboardings.list_for_pond(s.ids["a"], s.ids["ua"], True) == []  # 旧页面看到的不变
    assert_reason(s, lambda: others(s.outsider), "RESOURCE_NOT_FOUND")
    s.acting(s.first)
    step(s, state, "cancel")
    cleanup(s)
    assert others(s.second)[0]["restartable"] is True


def test_lookup_states(scene):
    s = scene
    assert lookup(s, s.first) == {"state": "NEW"}
    # 盒子上有身份但库里查不到：说不清是谁的，不能说没登记过
    assert lookup(s, s.first, session=str(uuid4())) == REGISTERED
    assert lookup(s, s.first, has_identity=True) == REGISTERED
    state = detect(s, start(s, s.first))
    session = state["id"]
    mine = lookup(s, s.first)
    assert (mine["state"], mine["session_id"]) == ("IN_PROGRESS_MINE", session)
    other = lookup(s, s.second)
    assert set(other) == {"state", "actor_name", "expires_at"}
    assert (other["state"], other["actor_name"]) == ("IN_PROGRESS_OTHER", "甲")
    assert lookup(s, s.outsider, unit="ub") == REGISTERED  # 同公司但管不到那口塘
    s.acting(s.first)
    step(s, state, "cancel")
    cleanup(s)
    unit_name = s.conn.execute(
        "SELECT name FROM farm.production_units WHERE unit_id=%s", (s.ids["ua"],)
    ).fetchone()[0]
    expected = {
        "state": "RESTARTABLE", "session_id": session, "name": "东边盒子",
        "unit_id": s.ids["ua"], "unit_name": unit_name,
    }  # fmt: skip
    assert lookup(s, s.second) == lookup(s, s.second, session=session, has_identity=True) == expected
    assert lookup(s, s.second, session=str(uuid4())) == REGISTERED  # 盒子上写的会话对不上
    assert lookup(s, s.second, has_identity=True) == REGISTERED
    assert lookup(s, s.outsider, unit="ub") == REGISTERED
    assert_reason(s, lambda: lookup(s, s.outsider), "RESOURCE_NOT_FOUND")  # 选的塘自己就管不到
    assert_reason(s, lambda: lookup(s, s.reader), "(RESOURCE_NOT_FOUND|FUNCTION_FORBIDDEN)")
    rows = s.conn.execute(
        "SELECT object_id,context->>'reason_code' FROM iot.audit_logs WHERE object_type='gateway_hardware' "
        "AND actor_id=%s",
        (s.second,),
    ).fetchall()
    digest = hashlib.sha256(s.uid.encode()).hexdigest()
    assert {row[0] for row in rows} == {digest}
    assert {row[1] for row in rows} == {
        "GATEWAY_LOOKUP_" + name for name in ("IN_PROGRESS_OTHER", "RESTARTABLE", "REGISTERED")
    }


def test_lookup_hides_other_companies(scene):
    s = scene
    detect(s, start(s, s.first))
    other_org = str(uuid4())
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "INSERT INTO iot.organizations SELECT (jsonb_populate_record(o,jsonb_build_object("
        "'organization_id',%s::text,'code',%s::text))).* FROM iot.organizations o WHERE organization_id=%s",
        (other_org, "R138-" + other_org, s.ids["org"]),
    )
    # 把盒子所在基地整个划给别家，自己改站在原公司的另一个基地上查
    s.conn.execute("UPDATE iot.stations SET organization_id=%s WHERE station_id=%s", (other_org, s.ids["a"]))
    s.conn.execute("SET LOCAL session_replication_role=origin")
    assert lookup(s, s.outsider, unit="ub") == REGISTERED
    assert lookup(s, s.actor, unit="ub") == REGISTERED


def retire_row(s, gateway, disposition):
    """直接补一条拆回 / 报废登记；登记流程本身在别处测。"""
    s.conn.execute("SET LOCAL session_replication_role=replica")
    resources = [{"kind": "GATEWAY", "id": gateway}]
    s.conn.execute(
        "INSERT INTO farm.collection_changes(organization_id,record_id,revision,operation,change_kind,occurred_at,"
        "submitted_by,original_author_id,reason,payload,resources,before_value,after_value,review_requirement) "
        "VALUES(%s,gen_random_uuid(),1,'CREATE','RETIRE',clock_timestamp(),%s,%s,'合成',%s,%s,'{}','{}',"
        "'EXEMPT')",
        (
            s.ids["org"], s.ids["user"], s.ids["user"],
            Jsonb({"gateway_id": gateway, "disposition": disposition}), Jsonb(resources),
        ),
    )  # fmt: skip
    s.conn.execute("SET LOCAL session_replication_role=origin")


def test_lookup_detached_and_scrapped(scene):
    s = scene
    state = detect(s, start(s, s.first))
    gateway = state["gateway_id"]
    retire_row(s, gateway, "DETACHED")
    assert lookup(s, s.first) == REGISTERED  # 没上线过的拆回盒子里没有能用的程序
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(
        "UPDATE iot.gateway_onboardings SET phase='READY',ready_at=now() WHERE id=%s", (state["id"],)
    )
    s.conn.execute("SET LOCAL session_replication_role=origin")
    assert lookup(s, s.first) == {"state": "DETACHED_SAME_BASE", "gateway_id": gateway, "name": "东边盒子"}
    other = lookup(s, s.actor, unit="ub")
    base = s.conn.execute("SELECT name FROM iot.stations WHERE station_id=%s", (s.ids["a"],)).fetchone()[0]
    assert other == {"state": "DETACHED_OTHER_BASE", "name": "东边盒子", "station_name": base}
    assert lookup(s, s.outsider, unit="ub") == REGISTERED  # 管不到原基地
    retire_row(s, gateway, "SCRAPPED")
    assert lookup(s, s.first) == {"state": "SCRAPPED"}
    assert lookup(s, s.outsider, unit="ub") == REGISTERED


def test_latest_marks_exactly_one_bundle_per_model(scene):
    s = scene
    newest, older = s.bundle(MODEL, "2.1.6"), s.bundle(MODEL, "2.1.6")
    s.conn.execute("SET LOCAL session_replication_role=replica")
    s.conn.execute(  # 同一个事务里登记的两版时间一样，拉开一版
        "UPDATE iot.sensor_app_releases r SET registered_at=registered_at-interval '1 day' "
        "FROM iot.gateway_install_bundles b WHERE b.release_id=r.release_id AND b.bundle_id=%s",
        (older,),
    )
    s.conn.execute("SET LOCAL session_replication_role=origin")
    s.bundle("ED2-V1", "0.1.1")
    session = start(s, s.actor)["id"]
    for rows in (s.onboardings.bundles(), s.onboardings.bundles(session)):
        assert all(type(row["latest"]) is bool for row in rows)
        latest = [row["hardware"] for row in rows if row["latest"]]
        assert sorted(latest) == sorted({row["hardware"] for row in rows}) == ["ED1-V2", "ED2-V1"]
        assert next(row for row in rows if row["bundle_id"] == newest)["latest"] is True


def test_retirement_matches_the_farm_service(collection_scene):
    c = collection_scene
    gateway = c.gateways[0]
    for code in ("collection.read", "collection.deploy", "collection.correct", "collection.void"):
        c.s.grant(c.s.ids["user"], code, True)

    def same(expected):
        python_side = c.run(lambda tx: service.retirement(tx, gateway))
        found = c.sql("SELECT farm.gateway_retirement(%s) AS r", (gateway,))[0]["r"]
        assert found == (python_side and python_side["disposition"]) == expected

    same(None)
    c.deploy(gateway)
    same(None)
    _retire(c, gateway, AT + timedelta(days=2))
    same("DETACHED")
    moved = c.deploy(gateway, c.s.ids["ub"], AT + timedelta(days=4))
    same(None)
    c.run(
        lambda tx: service.correct(
            tx, moved["change_id"],
            c.command(m.ChangeCorrection, [("GATEWAY", gateway)], occurred_at=AT + timedelta(days=5)),
        )
    )  # fmt: skip
    same(None)
    latest = c.sql(
        "SELECT change_id FROM farm.collection_changes WHERE change_kind='DEPLOY' AND payload->>'gateway_id'=%s "
        "ORDER BY received_at DESC LIMIT 1",
        (gateway,),
    )[0]["change_id"]
    c.run(lambda tx: service.void(tx, latest, c.command(m.ChangeVoid, [("GATEWAY", gateway)])))
    same("DETACHED")  # 撤掉后来那次装塘，又回到拆回
    c.deploy(gateway, c.s.ids["ub"], AT + timedelta(days=6))
    _retire(c, gateway, AT + timedelta(days=7), service.scrap)
    same("SCRAPPED")


NEW_FUNCTIONS = {
    "farm.onboarding_actor_name(uuid)": ["huahai_admin_data_rpc_owner"],
    "farm.gateway_retirement(uuid)": [],
    "farm.gateway_hardware_facts(text,uuid,uuid)": ["huahai_admin_data_rpc_owner"],
    "admin_rpc.gateway_restart_prior(uuid)": [],
    "admin_rpc.gateway_onboarding_restart(uuid,uuid,text,text,text,uuid)": ["huahai_admin_login"],
    "admin_rpc.gateway_initial_onboarding_others(uuid,uuid)": ["huahai_admin_login"],
    "admin_rpc.gateway_hardware_lookup(uuid,text,uuid,boolean,uuid)": ["huahai_admin_login"],
}


def everything(s):
    return s.conn.execute(
        "SELECT md5(string_agg(p.oid::regprocedure::text||p.prosrc||p.proowner::regrole||coalesce(p.proacl::text,'')"
        "||coalesce(p.proconfig::text,''),'' ORDER BY p.oid::regprocedure::text)) FROM pg_proc p "
        "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname IN('admin_rpc','farm','iot','iam')"
    ).fetchone()[0]


def test_138_grants_rollback_and_rerun(scene):
    s = scene
    rows = s.conn.execute(
        "SELECT f.name,p.prosecdef,p.proowner::regrole::text,ARRAY(SELECT CASE a.grantee WHEN 0 THEN 'PUBLIC' "
        "ELSE a.grantee::regrole::text END FROM aclexplode(p.proacl) a WHERE a.grantee<>p.proowner) "
        "FROM unnest(%s::text[]) f(name) JOIN pg_proc p ON p.oid=to_regprocedure(f.name)",
        (list(NEW_FUNCTIONS),),
    ).fetchall()
    assert {row[0]: row[3] for row in rows} == NEW_FUNCTIONS and all(row[1] for row in rows)
    assert all(
        row[2]
        == ("huahai_farm_iot_read_owner" if row[0].startswith("farm.") else "huahai_admin_data_rpc_owner")
        for row in rows
    )
    applied = everything(s)
    run_file(s, UP)
    assert everything(s) == applied
    run_file(s, DOWN)
    rolled_back = everything(s)
    run_file(s, DOWN)
    assert everything(s) == rolled_back != applied
    body = "SELECT prosrc FROM pg_proc WHERE oid='iot.mqtt_initial_retry_authorized(uuid)'::regprocedure"
    assert "prior.actor_id=s.actor_id" in s.conn.execute(body).fetchone()[0]
    run_file(s, UP)
    assert everything(s) == applied


def test_138_aborts_when_a_body_is_not_the_reviewed_one(scene):
    s = scene
    run_file(s, DOWN)
    name = "admin_rpc.gateway_initial_mqtt_guard(jsonb)"
    definition = s.conn.execute("SELECT pg_get_functiondef(%s::regprocedure)", (name,)).fetchone()[0]
    s.conn.execute(definition.replace("'expected_version',0", "'expected_version',9"))
    with pytest.raises(Exception, match="138 被拒绝"):
        run_file(s, UP)
    assert (
        s.conn.execute(
            "SELECT to_regprocedure('admin_rpc.gateway_onboarding_restart(uuid,uuid,text,text,text,uuid)')"
        ).fetchone()[0]
        is None
    )
