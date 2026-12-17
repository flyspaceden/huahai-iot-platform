"""134 设备资料一次取齐：两个只读函数的范围和权限、换过探头不串、列表不漏盒子、查询次数不随台数增加。

只在显式指定的本机审计库运行。"""
# ruff: noqa: F401,F811

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb
from test_collection_postgres import collection_scene
from test_gateway_hardware_130_postgres import NEXT, begin, run_file, scene
from test_pond_maps_postgres import data, iam_client, isolated_scene, maps_scene

from huahai_iot_farm import device_board, device_facts

UP = NEXT / "134_device_read_facts.sql"
DOWN = NEXT / "rollback/134_device_read_facts_down.sql"
DOWN_138 = NEXT / "rollback/138_gateway_install_restart_down.sql"
FUNCTIONS = ["farm.device_box_facts(uuid[])", "farm.device_probe_readings(uuid[])"]
OWNER, RUNTIME = "huahai_farm_iot_read_owner", "huahai_farm_runtime"


def read(s, function, gateways, organization):
    """用农事运行角色读，走真实的行级安全和授权。"""
    with s.conn.transaction():
        s.conn.execute("SET LOCAL ROLE " + RUNTIME)
        s.conn.execute("SELECT set_config('farm.organization_id',%s,true)", (organization,))
        cursor = s.conn.execute(f"SELECT * FROM farm.{function}(%s::uuid[])", (gateways,))
        names = [column.name for column in cursor.description]
        rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
        s.conn.execute("RESET ROLE")
    return rows


def stored(execute, gateway, station, channel, asset, observed, *, revision=1, physical=None, value=5.2):
    """直接写一条已入库读数（触发器同步到 iot.channel_public_latest）。"""
    event, at = str(uuid4()), int(observed.timestamp() * 1000)
    frozen = {
        "gateway_id": gateway, "station_id": station, "channel_id": channel, "config_revision": revision,
        "asset_id": asset, "metric_code": 41206, "unit": "mg/L", "value": value, "quality": "GOOD",
        "source_type": "DEVICE",
    }
    if physical:
        frozen["collection_provenance"] = {"physical_asset_id": physical}
    execute(
        "INSERT INTO iot.channel_ingest(event_id,gateway_id,station_id,message_id,payload_hash,"
        "canonical_payload,frozen,stream_key,storage_ts_ms,observed_at_ms,state,stored_at) "
        "VALUES(%s,%s,%s,%s,%s,'{}',%s,%s,%s,%s,'STORED',now())",
        (event, gateway, station, event, "a" * 64, Jsonb(frozen),
         hashlib.sha256(f"{gateway}{channel}{revision}".encode()).hexdigest(), at, at),
    )


def test_box_facts_own_company_only_and_step_before_cancel(scene):
    s = scene
    running, cancelled = begin(s), begin(s)
    for phase in ("DETECTED", "CANCEL_PENDING", "CANCELLED"):
        s.conn.execute("UPDATE iot.gateway_onboardings SET phase=%s WHERE id=%s", (phase, cancelled["id"]))
    boxes = [running["gateway_id"], cancelled["gateway_id"]]
    rows = {str(row["gateway_id"]): row for row in read(s, "device_box_facts", boxes, s.ids["org"])}
    steps = {key: (str(r["session_id"]), r["session_phase"], r["session_step"]) for key, r in rows.items()}
    assert steps == {
        running["gateway_id"]: (running["id"], "DRAFT", "DRAFT"),
        cancelled["gateway_id"]: (cancelled["id"], "CANCELLED", "DETECTED"),
    }
    first = rows[running["gateway_id"]]
    assert first["session_actor_name"] == "型号名单合成账号" and first["session_mine"] is False
    assert first["ever_ready"] is False and first["gateway_version"] >= 1 and first["session_expires_at"]
    assert read(s, "device_box_facts", boxes, str(uuid4())) == []
    assert read(s, "device_box_facts", boxes, "") == []


def test_readings_of_swapped_probes_on_one_channel_stay_apart(scene):
    s = scene
    gateway, old, new = begin(s)["gateway_id"], str(uuid4()), str(uuid4())
    now = datetime.now(UTC).replace(microsecond=0)
    # 同一通道、同一技术编号：旧探头那版设置的读数时间反而更新，也不能盖住新探头的
    stored(s.conn.execute, gateway, s.ids["a"], "do", "probe", now, revision=1, physical=old, value=1.5)
    stored(s.conn.execute, gateway, s.ids["a"], "do", "probe", now - timedelta(minutes=5), revision=2,
           physical=new, value=2.5)
    rows = read(s, "device_probe_readings", [gateway], s.ids["org"])
    latest = {r["physical_asset_id"]: (r["value_text"], r["observed_at"], r["config_revision"]) for r in rows}
    assert latest == {
        old: ("1.5", now, 1), new: ("2.5", now - timedelta(minutes=5), 2),
    }
    assert read(s, "device_probe_readings", [gateway], str(uuid4())) == []
    assert read(s, "device_probe_readings", [gateway], "") == []


def access(s):
    """(两个函数的契约, 属主在两张接入表上能读的列, 134 建的策略数)"""
    functions = s.conn.execute(
        "SELECT r.rolname,p.prosecdef,p.provolatile,p.proconfig,has_function_privilege(%s,p.oid,'EXECUTE'),"
        "has_function_privilege('public',p.oid,'EXECUTE') FROM unnest(%s::text[]) f "
        "JOIN pg_proc p ON p.oid=to_regprocedure(f) JOIN pg_roles r ON r.oid=p.proowner",
        (RUNTIME, FUNCTIONS),
    ).fetchall()
    columns = s.conn.execute(
        "SELECT relname,array_agg(attname::text ORDER BY attname) FROM pg_attribute "
        "JOIN pg_class c ON c.oid=attrelid WHERE attnum>0 AND NOT attisdropped "
        "AND attrelid IN ('iot.gateway_onboardings'::regclass,'iot.gateway_onboarding_events'::regclass) "
        "AND has_column_privilege(%s,attrelid,attnum,'SELECT') GROUP BY 1",
        (OWNER,),
    ).fetchall()
    policies = s.conn.execute(
        "SELECT count(*) FROM pg_policy WHERE polname='farm_device_facts_read'"
    ).fetchone()[0]
    return functions, dict(columns), policies


def test_least_privilege_reapply_rollback_and_upgrade_again(scene):
    s = scene
    from_132 = ["created_at", "gateway_id", "phase"]
    installed = (
        [(OWNER, True, "s", ["search_path=pg_catalog"], True, False)] * 2,
        {
            "gateway_onboardings": [
                "actor_id", "created_at", "error_code", "expires_at", "gateway_id", "id", "phase", "ready_at",
            ],
            "gateway_onboarding_events": ["event_id", "phase", "previous_phase", "session_id"],
        },
        1,
    )
    run_file(s, DOWN_138)  # 138 和 134 授了同样的几列：回退 138 不能把 134 要用的收走
    assert access(s) == installed
    run_file(s, UP)
    run_file(s, UP)
    assert access(s) == installed
    run_file(s, DOWN)
    run_file(s, DOWN)
    assert access(s) == ([], {"gateway_onboardings": from_132}, 0)
    run_file(s, UP)
    assert access(s) == installed


@pytest.fixture
def boxes(collection_scene):
    c = collection_scene
    for code in ("read", "register", "deploy"):
        c.s.grant(c.s.ids["user"], "collection." + code, True)
    return c


def add_boxes(c, count):
    added = [str(uuid4()) for _ in range(count)]
    for gateway in added:
        c.sql(
            "INSERT INTO iot.gateways(gateway_id,station_id,gateway_code,node_id,auth_status) "
            "VALUES(%s,%s,%s,%s,'PENDING')",
            (gateway, c.s.ids["a"], "F134-" + gateway, "f134-" + gateway),
        )
    return added


def test_board_lists_all_51_boxes(boxes):
    """走真实接口：请求默认一页 50 条，设备清单不跟着截断。"""
    c = boxes
    expected = {*c.gateways, *add_boxes(c, 49)}
    assert len(expected) == 51
    result = data(c.s.admin.get(c.s.base + "/device-board"))
    assert {item["device_id"] for item in result["items"]} == expected
    assert result["summary"]["NOT_INSTALLED"] == 51


def test_board_query_count_does_not_grow(boxes):
    c = boxes

    def counted():
        def call(tx):
            statements, original = [], tx.connection.execute
            tx.connection.execute = lambda *args, **kw: statements.append(args[0]) or original(*args, **kw)
            try:
                found = device_board.devices(tx)["items"]
            finally:
                del tx.connection.execute
            return statements, found

        return c.run(call)

    for gateway in c.gateways:
        c.deploy(gateway)
    c.register()
    few, shown = counted()
    assert len(shown) == 3
    for gateway in add_boxes(c, 10):
        c.deploy(gateway)
    many, shown = counted()
    assert len(shown) == 13
    assert len(few) == len(many), "\n".join(map(str, many))


def test_load_carries_the_facts_states_need(boxes):
    """联系时间三项、设置版本和保存时间、会话、探头间隔和停用；按塘成员拿不到机身编号和装机人。"""
    c = boxes
    gateway, loose = c.gateways
    c.deploy(gateway, c.s.ids["ua"])
    sensor = c.register()["physical_asset_id"]
    device = c.payloads[gateway]["config"]["devices"][0]
    now = datetime.now(UTC).replace(microsecond=0)
    actor = c.sql("SELECT created_by FROM iot.gateway_credentials WHERE gateway_id=%s", (gateway,))[0][
        "created_by"
    ]
    seen_at, observed_at = now - timedelta(minutes=9), now - timedelta(minutes=3)
    c.sql("UPDATE iot.gateways SET last_seen_at=%s WHERE gateway_id=%s", (seen_at, gateway))
    c.sql(
        "INSERT INTO iot.sensor_control_state(gateway_id,node_id,control_epoch,current_boot_nonce,boot_id,"
        "last_hello_at) VALUES(%s,%s,1,'nonce','boot',%s)",
        (gateway, "col-" + gateway, now),
    )
    for box, phase in ((gateway, "READY"), (loose, "CANCELLED")):
        c.sql(
            "INSERT INTO iot.gateway_onboardings(gateway_id,station_id,actor_id,key_hash,phase,ready_at) "
            "VALUES(%s,%s,%s,%s,%s,%s)",
            (box, c.s.ids["a"], actor, hashlib.sha256(box.encode()).hexdigest(), phase,
             now if phase == "READY" else None),
        )
    stored(c.sql, gateway, c.s.ids["a"], device["channels"][0]["channel_id"], device["asset_id"],
           observed_at, physical=str(sensor))

    facts = c.run(device_facts.load)
    box, probe = facts.boxes[UUID(gateway)], facts.probes[UUID(str(sensor))]
    assert (box.last_observed_at, box.last_seen_at, box.last_hello_at, box.last_contact_at) == (
        observed_at, seen_at, now, now)
    assert (box.desired_revision, box.reported_revision, box.sync_status) == (1, 1, "APPLIED")
    assert box.desired_created_at and box.serial_no and box.auth_status == "ACTIVE"
    assert (box.session.phase, box.session.actor_name, box.ever_ready) == ("READY", "隔离设备配置作者", True)
    assert str(box.unit["unit_id"]) == c.s.ids["ua"] and str(box.station["station_id"]) == c.s.ids["a"]
    assert box.has_probe and not box.needs_review
    assert (probe.asset_id, probe.interval_seconds, probe.disabled) == (device["asset_id"], 30, False)
    assert probe.installed and probe.installed_at and probe.deployed_at
    assert [(r["value_text"], r["observed_at"]) for r in probe.readings] == [("5.2", observed_at)]
    assert facts.cancelled(loose) and not facts.cancelled(gateway)

    only = c.run(lambda tx: device_facts.load(tx, [UUID(loose)]))
    assert set(only.boxes) == {UUID(loose)} and only.probes == {}

    c.sql(
        "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,granted_by)"
        " SELECT %s,membership_id,%s,%s FROM farm.company_memberships"
        " WHERE organization_id=%s AND user_id=%s",
        (c.s.ids["org"], c.s.ids["ua"], c.s.ids["user"], c.s.ids["org"], c.s.ids["peer"]),
    )
    mine = c.run(device_facts.load, c.s.ids["peer"])
    assert set(mine.boxes) == {UUID(gateway)} and set(mine.probes) == set(facts.probes)
    seen = mine.boxes[UUID(gateway)]
    assert (seen.serial_no, seen.session.actor_name, seen.expected) == (None, None, None)
