"""调球机 Task 1：迁移 149（指令表、预览图表、下发和收结果的库函数）。

前提：本机专用测试库已执行 149（.local/farm-dev/owner-dsn）。每个用例一个不提交的事务，结束整体回滚。
属主造公司 / 盒子 / 球机 / 视角和指令行；hello、下发、回报照线上用的角色 SET ROLE 后调库函数。
只测主流程和权限安全。
"""

import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_orchard_camera_120_postgres import OWNER_DSN, _camera, _company, _insert, _view

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "149_camera_ptz_adjust.sql"
DOWN = NEXT / "rollback/149_camera_ptz_adjust_down.sql"
DISPATCH, INTAKE, RUNTIME = "huahai_config_dispatch", "huahai_camera_intake", "huahai_farm_runtime"
HASH = "a" * 64


@pytest.fixture
def owner():
    if not OWNER_DSN.exists():
        pytest.skip("未起本机专用测试库")
    with psycopg.connect(OWNER_DSN.read_text().strip(), row_factory=dict_row) as c:
        assert c.info.host == "127.0.0.1" and c.info.dbname == "huahai_farm_local_20261015"
        try:
            yield c
        finally:
            c.rollback()


def _box(c, user, name):
    """一家公司 + 能过身份核对的测试盒子 + 收图用的系统任务账号 + 3 号球机的预置位 2。"""
    farm = _company(c, user, name)
    c.execute(
        "UPDATE iot.stations SET source_type='TEST_GENERATOR',data_truth='TEST_ONLY' WHERE station_id=%s",
        (farm.station,),
    )
    c.execute(
        "INSERT INTO iot.mqtt_identities(gateway_id,node_id,username,client_id,status,sync_status,source_policy,"
        "credential_version,expires_at) VALUES(%s,%s,%s,%s,'ACTIVE','SYNCED','TEST_ONLY',1,now()+interval '1 day')",
        (farm.gateway, farm.code, farm.code, farm.code),
    )
    actor = _insert(c, "farm.business_users", display_name="系统任务")["user_id"]
    member = _insert(
        c, "farm.company_memberships", organization_id=farm.org, user_id=actor,
        role_code="FARMER", scope_mode="ALL_COMPANY",
    )["membership_id"]  # fmt: skip
    _insert(c, "farm.runtime_task_actors", organization_id=farm.org, actor_id=actor, membership_id=member)
    farm.ptz = _camera(c, farm, slot_no=3, kind="PTZ")
    farm.view = _view(c, farm, farm.ptz, preset_no=2, name="球机预置位2")
    return farm


@pytest.fixture
def scene(owner):
    user = _insert(owner, "farm.business_users", user_id=uuid4(), display_name="调球机用例")["user_id"]
    return SimpleNamespace(
        c=owner, user=user, mine=_box(owner, user, "示例果园"), other=_box(owner, user, "示例果园二")
    )


def call(c, role, sql, params=(), org=None):
    """以某个角色执行一句；报错只退这一句，角色和公司设置都还原。"""
    with c.transaction():
        c.execute("SET LOCAL ROLE " + role)
        if org:
            c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(org),))
        row = c.execute(sql, params).fetchone()
        c.execute("RESET ROLE")
        c.execute("SELECT set_config('farm.organization_id','',true)")
    return next(iter(row.values()))


def hello(s, farm, boot="boot-1", **capabilities):
    call(s.c, DISPATCH, "SELECT service_rpc.sensor_control_register_hello(%s,1,'nonce-1',%s,NULL,NULL,%s)",
         (farm.code, boot, Jsonb(capabilities)))  # fmt: skip


def command(s, farm, action="GOTO", direction=None, step=None, gateway=None):
    request = str(uuid4())
    s.c.execute(
        "INSERT INTO farm.camera_ptz_commands(request_id,organization_id,gateway_id,camera_id,unit_id,preset_no,"
        "action,direction,step,requested_by,expires_at) VALUES(%s,%s,%s,%s,%s,2,%s,%s,%s,%s,"
        "clock_timestamp()+interval '90 seconds')",
        (
            request,
            farm.org,
            gateway or farm.gateway,
            farm.ptz["camera_id"],
            farm.field,
            action,
            direction,
            step,
            s.user,
        ),
    )
    return request


def claim(s):
    return call(s.c, DISPATCH, "SELECT service_rpc.camera_ptz_claim()")


def sent(s, farm, action="GOTO", **kwargs):
    """一条指令走到“已发出”，返回 claim 给的内容。"""
    request = command(s, farm, action, **kwargs)
    job = claim(s)
    assert job["request_id"] == request
    assert call(s.c, DISPATCH, "SELECT service_rpc.camera_ptz_mark(%s,%s,%s,'SENT',NULL)",
                (request, job["seq"], HASH))  # fmt: skip
    return job


def record(
    s, job, status="OK", boot="boot-1", failure=None, pan=239, tilt=0, zoom=Decimal("5.1"), observed=None
):
    return call(
        s.c, DISPATCH, "SELECT service_rpc.camera_ptz_record(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (job["request_id"], job["node"], job["epoch"], job["nonce"], boot, job["seq"], HASH, status, failure,
         pan, tilt, zoom, observed or int(time.time() * 1000)),
    )  # fmt: skip


def row(s, request):
    return s.c.execute("SELECT * FROM farm.camera_ptz_commands WHERE request_id=%s", (request,)).fetchone()


def test_claim_needs_fresh_hello_with_capability(scene):
    s = scene
    request = command(s, s.mine)
    hello(s, s.mine)
    assert claim(s) is None
    hello(s, s.mine, camera_ptz_v1=True)
    job = claim(s)
    assert {k: job[k] for k in ("request_id", "node", "camera_no", "preset_no", "action", "direction", "step")} == {
        "request_id": request, "node": s.mine.code, "camera_no": 3, "preset_no": 2, "action": "GOTO",
        "direction": None, "step": None,
    }  # fmt: skip
    assert (job["boot_id"], job["seq"]) == ("boot-1", 2)  # 命令序号空一个
    assert row(s, request)["status"] == "RESERVED"
    assert "lan_address" not in json.dumps(job) and "192.168" not in json.dumps(job)


def test_one_active_command_per_box(scene):
    s = scene
    # 相机不在这台盒子上：不让下单（不然会发到别家盒子、占别家的名额）
    with pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_PTZ_CAMERA_INVALID"), s.c.transaction():
        command(s, s.mine, gateway=s.other.gateway)
    request = command(s, s.mine)
    with pytest.raises(psycopg.errors.UniqueViolation), s.c.transaction():
        command(s, s.mine, "STEP", "LEFT", "SMALL")
    # 运行账号只能把到点的改成 EXPIRED，不能伪造结果
    with pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_PTZ_STATUS_INVALID"):
        call(s.c, RUNTIME, "UPDATE farm.camera_ptz_commands SET status='OK' WHERE request_id=%s RETURNING status",
             (request,), org=s.mine.org)  # fmt: skip


def test_record_ok_step_keeps_position(scene):
    s = scene
    hello(s, s.mine, camera_ptz_v1=True)
    job = sent(s, s.mine, "STEP", direction="LEFT", step="SMALL")
    assert (job["direction"], job["step"]) == ("LEFT", "SMALL")
    assert record(s, job, pan=Decimal("245.5"), tilt=-3, zoom=Decimal("4.2")) is True
    done = row(s, job["request_id"])
    assert (done["status"], done["pan_deg"], done["tilt_deg"], done["zoom"]) == (
        "OK",
        Decimal("245.5"),
        -3,
        Decimal("4.2"),
    )
    assert done["view_id"] is None


def test_record_rejects_stale_boot_or_late(scene):
    s = scene
    hello(s, s.mine, camera_ptz_v1=True)
    job = sent(s, s.mine)
    # 换了启动轮次：丢掉这条（记日志、返回 false），不让下发服务整个退出
    assert record(s, job, boot="boot-2") is False
    assert row(s, job["request_id"])["status"] == "SENT"
    s.c.execute(
        "UPDATE farm.camera_ptz_commands SET created_at=created_at-interval '101 seconds',"
        "expires_at=expires_at-interval '101 seconds' WHERE request_id=%s",
        (job["request_id"],),
    )
    late = row(s, job["request_id"])
    assert record(s, job, observed=int(late["expires_at"].timestamp() * 1000)) is False
    assert row(s, job["request_id"])["status"] == "SENT"


def test_save_adds_one_view_version_even_if_repeated(scene):
    s = scene
    hello(s, s.mine, camera_ptz_v1=True)
    assert record(s, sent(s, s.mine), pan=239) is True
    job = sent(s, s.mine, "SAVE")
    assert record(s, job, pan=251, tilt=-2, zoom=4) is True
    # qos1 重发：已经收过，for_result 不再给，记也记不进
    assert call(s.c, DISPATCH, "SELECT service_rpc.camera_ptz_for_result(%s,%s)",
                (job["request_id"], s.mine.code)) is None  # fmt: skip
    assert record(s, job, pan=251, tilt=-2, zoom=4) is False
    views = s.c.execute(
        "SELECT * FROM farm.camera_views WHERE camera_id=%s AND preset_no=2 ORDER BY created_at,view_id",
        (s.mine.ptz["camera_id"],),
    ).fetchall()
    assert len(views) == 2
    old, new = views
    assert (new["unit_id"], new["name"], new["purpose"], new["active"]) == (
        old["unit_id"],
        old["name"],
        old["purpose"],
        old["active"],
    )
    assert (new["ptz_pan_deg"], new["ptz_tilt_deg"], new["ptz_zoom"]) == (251, -2, 4)
    assert new["ptz_before"]["pan_deg"] == 239 and str(new["ptz_command_id"]) == job["request_id"]
    assert new["created_by"] == s.user and old["ptz_command_id"] is None
    assert row(s, job["request_id"])["view_id"] == new["view_id"]
    # 运行账号不能自己写“方向调整”的几列
    with pytest.raises(psycopg.errors.CheckViolation, match="CAMERA_VIEW_PTZ_INVALID"):
        call(s.c, RUNTIME,
             "INSERT INTO farm.camera_views(organization_id,camera_id,preset_no,unit_id,purpose,name,created_by,"
             "ptz_command_id,ptz_pan_deg) VALUES(%s,%s,2,%s,'PANORAMA','x',%s,%s,1) RETURNING view_id",
             (s.mine.org, s.mine.ptz["camera_id"], s.mine.field, s.user, job["request_id"]), org=s.mine.org)  # fmt: skip


def test_second_save_records_previous_save_as_before(scene):
    """同一次调整里存两次：第二次的“调整前”是第一次存下的位置，不是开头 GOTO 的。"""
    s = scene
    hello(s, s.mine, camera_ptz_v1=True)
    assert record(s, sent(s, s.mine), pan=239) is True
    assert record(s, sent(s, s.mine, "SAVE"), pan=251, tilt=-2, zoom=4) is True
    assert record(s, sent(s, s.mine, "STEP", direction="LEFT", step="SMALL"), pan=260) is True
    second = sent(s, s.mine, "SAVE")
    assert record(s, second, pan=260, tilt=-2, zoom=4) is True
    latest = s.c.execute(
        "SELECT * FROM farm.camera_views WHERE ptz_command_id=%s", (second["request_id"],)
    ).fetchone()
    assert (latest["ptz_pan_deg"], latest["ptz_before"]["pan_deg"]) == (260, 251)
    assert row(s, second["request_id"])["before_pan_deg"] == 251


def test_box_state_reads_only_own_company(scene):
    s = scene

    def state(farm):
        return call(s.c, RUNTIME, "SELECT farm.camera_ptz_box_state(%s)", (farm.gateway,), org=s.mine.org)

    hello(s, s.mine)
    assert state(s.mine) == "UNSUPPORTED"
    hello(s, s.mine, camera_ptz_v1=True)
    assert state(s.mine) == "READY"
    hello(s, s.mine, boot="boot-2")  # 重启后换成旧程序：上一轮的能力不算
    assert state(s.mine) == "UNSUPPORTED"
    hello(s, s.mine, boot="boot-3", camera_ptz_v1=True)
    assert state(s.mine) == "READY"
    s.c.execute("UPDATE iot.sensor_control_state SET last_hello_at=now()-interval '2 minutes' WHERE gateway_id=%s",
                (s.mine.gateway,))  # fmt: skip
    assert state(s.mine) == "OFFLINE"
    hello(s, s.other, camera_ptz_v1=True)
    with pytest.raises(psycopg.errors.RaiseException, match="HUAI_REASON:RESOURCE_NOT_FOUND"):
        state(s.other)
    # 运行账号只能读指令表、插待发、改状态；预览图表只能读
    assert (
        call(s.c, RUNTIME, "SELECT has_column_privilege('farm.camera_ptz_commands','pan_deg','UPDATE')")
        is False
    )
    assert call(s.c, RUNTIME, "SELECT has_table_privilege('farm.camera_ptz_previews','INSERT')") is False


def test_preview_begin_upload_complete_and_purge(scene):
    s = scene
    request = command(s, s.mine)
    now = datetime.now(UTC).isoformat()

    def begin(req, size=80000, at=now, farm=s.mine):
        return call(s.c, INTAKE, "SELECT farm.camera_preview_begin(%s,%s,%s,%s,%s,%s,%s)",
                    (farm.code, uuid4().hex, req, at, size, "b" * 64, HASH))  # fmt: skip

    an_hour_ago = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    assert begin(request, at=an_hour_ago) == {"state": "REJECTED", "reason": "BAD_TIME"}
    with pytest.raises(psycopg.errors.RaiseException, match="VALIDATION_FAILED"):
        begin(request, size=0)
    upload = begin(request)
    assert upload["state"] == "UPLOAD" and set(upload) == {"state", "upload_id"}
    target = call(
        s.c, INTAKE, "SELECT farm.camera_preview_target(%s,%s,%s)", (s.mine.code, upload["upload_id"], HASH)
    )
    assert (target["byte_size"], target["sha256"]) == (80000, "b" * 64)
    done = call(
        s.c,
        INTAKE,
        "SELECT farm.camera_preview_complete(%s,%s,1920,1080)",
        (s.mine.code, upload["upload_id"]),
    )
    asset = s.c.execute("SELECT * FROM farm.media_assets WHERE asset_id=%s", (target["asset_id"],)).fetchone()
    assert (asset["upload_state"], asset["upload_purpose"]) == ("VERIFIED", "CAMERA_PREVIEW")
    assert done["preview_id"] and begin(request) == {"state": "DONE"}
    stuck_request = command(s, s.other)
    assert begin(stuck_request) == {"state": "REJECTED", "reason": "UNKNOWN_COMMAND"}
    assert s.c.execute("SELECT count(*) AS n FROM farm.camera_photos WHERE asset_id=%s",
                       (target["asset_id"],)).fetchone()["n"] == 0  # fmt: skip

    # 另一张被别的表引用了（旧版本能把预览图交给 AI 点数）：清理跳过它，照删其余的
    stuck = begin(stuck_request, farm=s.other)
    stuck_asset = call(s.c, INTAKE, "SELECT farm.camera_preview_target(%s,%s,%s)",
                       (s.other.code, stuck["upload_id"], HASH))["asset_id"]  # fmt: skip
    call(s.c, INTAKE, "SELECT farm.camera_preview_complete(%s,%s,640,360)",
         (s.other.code, stuck["upload_id"]))  # fmt: skip
    _insert(s.c, "farm.counting_jobs", organization_id=s.other.org, created_by=s.user, client_job_id=uuid4(),
            input_asset_id=stuck_asset)  # fmt: skip
    s.c.execute("UPDATE farm.camera_ptz_previews SET captured_at=now()-interval '8 days' "
                "WHERE request_id IN (%s,%s)", (request, stuck_request))  # fmt: skip
    purged = list(map(str, call(s.c, INTAKE, "SELECT farm.camera_preview_purge(100)")))
    assert target["asset_id"] in purged and stuck_asset not in purged
    assert s.c.execute("SELECT count(*) AS n FROM farm.camera_ptz_previews WHERE request_id=%s",
                       (stuck_request,)).fetchone()["n"] == 1  # fmt: skip
    assert s.c.execute(
        "SELECT (SELECT count(*) FROM farm.camera_ptz_previews WHERE request_id=%s)"
        "+(SELECT count(*) FROM farm.media_assets WHERE asset_id=%s) AS n", (request, target["asset_id"])
    ).fetchone()["n"] == 0  # fmt: skip


def run_file(c, path):
    """在本用例事务里执行迁移文件（去掉它自己的 BEGIN / COMMIT）。"""
    c.execute("DROP TABLE IF EXISTS _m149_contract")  # 正式执行时随提交消失
    lines = [line for line in path.read_text().splitlines() if line not in ("BEGIN;", "COMMIT;")]
    with c.transaction():
        c.execute("\n".join(lines))


def test_apply_twice_and_rollback(scene):
    c = scene.c

    def contract():
        return c.execute(
            "SELECT farm._history_contract_ok() AS ok,farm._history_contract_hash() AS h"
        ).fetchone()

    before = contract()
    run_file(c, UP)
    run_file(c, UP)
    assert contract() == before
    index = "iot.sensor_control_hello_events_gateway_received_idx"
    assert c.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (index,)).fetchone()["ok"]
    command(scene, scene.mine)
    with pytest.raises(psycopg.Error, match="149 回退被拒绝"):
        run_file(c, DOWN)
    # 共用测试库里可能有别的用例或演示留下的预览图：本事务里一起删（用例结束回滚）
    c.execute("DELETE FROM farm.camera_ptz_previews")
    c.execute("DELETE FROM farm.media_assets WHERE upload_purpose='CAMERA_PREVIEW'")
    c.execute("DELETE FROM farm.camera_ptz_commands")
    run_file(c, DOWN)
    run_file(c, DOWN)
    assert c.execute(
        "SELECT to_regclass('farm.camera_ptz_commands') IS NULL AND to_regclass('farm.camera_ptz_previews') IS NULL"
        " AND to_regprocedure('service_rpc.camera_ptz_claim()') IS NULL AND NOT EXISTS (SELECT 1 FROM pg_attribute"
        " WHERE attrelid='farm.camera_views'::regclass AND attname LIKE 'ptz_%%' AND NOT attisdropped)"
        " AND pg_get_constraintdef((SELECT oid FROM pg_constraint WHERE conname='media_assets_upload_purpose_check'))"
        " NOT LIKE '%%CAMERA_PREVIEW%%' AS gone"
    ).fetchone()["gone"]
    assert contract() == before
    run_file(c, UP)


def test_service_signs_dispatches_and_records_ok(scene):
    """下发服务端到端（真库 + 假 MQTT）：hello 带能力 → 发出的消息验签通过 → 模拟盒子回 OK
    → 行变 OK、位置入库。

    不走 147 的 hello 夹具：那套要审计库，本机审计库没升到 147 之后。
    """
    import hashlib
    from contextlib import contextmanager

    from psycopg.rows import tuple_row

    from huahai_iot.camera_ptz_service import CameraPtzControlService
    from huahai_iot.config_control import verify_control_envelope
    from huahai_iot_admin.camera_ptz_repository import ControlCameraPtzRepository

    s, key = scene, b"0123456789abcdef0123456789abcdef"  # 测试用假钥匙

    class AsDispatch:  # 线上下发服务用的角色，每次调用一个保存点
        def execute(self, sql, params=()):
            return s.c.cursor(row_factory=tuple_row).execute(sql, params)

    @contextmanager
    def connect():
        with s.c.transaction():
            s.c.execute("SET LOCAL ROLE " + DISPATCH)
            yield AsDispatch()
            s.c.execute("RESET ROLE")

    class Vault:
        def get_control_key(self, node):
            assert node == s.mine.code
            return key

    class Publisher:
        sent = []

        def publish(self, topic, raw, *, qos, retain):
            self.sent.append((topic, raw, qos, retain))
            return True

    publisher = Publisher()
    service = CameraPtzControlService(ControlCameraPtzRepository(connect), Vault(), publisher)
    request = command(s, s.mine, "STEP", "LEFT", "SMALL")
    hello(s, s.mine, camera_ptz_v1=True)
    assert service.dispatch_one() is True
    topic, raw, qos, retain = publisher.sent[0]
    assert (topic, qos, retain) == (f"huahai/control/v1/devices/{s.mine.code}/desired", 1, False)
    message = json.loads(raw)
    payload = message["payload"].encode()
    envelope = verify_control_envelope(
        message["envelope"], control_key=key, expected_node=s.mine.code, expected_epoch=1,
        current_nonce="nonce-1", min_seq=2, expected_kind="CAMERA_PTZ", payload=payload,
    )  # fmt: skip
    body = json.loads(payload)
    assert (body["request_id"], body["camera_no"], body["action"], body["direction"], body["step"]) == (
        request, 3, "STEP", "LEFT", "SMALL",
    )  # fmt: skip
    assert "192.168" not in message["payload"] and "password" not in message["payload"]
    digest = hashlib.sha256(payload).hexdigest()
    assert (row(s, request)["status"], row(s, request)["payload_hash"]) == ("SENT", digest)

    reply = json.dumps({
        "schema": "HH-CAMERA-PTZ-RESULT-v1", "node": s.mine.code, "epoch": 1, "nonce": "nonce-1",
        "boot_id": "boot-1", "seq": envelope.seq, "request_id": request, "payload_sha256": digest,
        "status": "OK", "error_code": None, "pan_deg": 245.5, "tilt_deg": -3, "zoom": 4.2,
        "observed_at_ms": int(time.time() * 1000),
    }).encode()  # fmt: skip
    diagnostic = f"huahai/control/v1/devices/{s.mine.code}/diagnostic"
    assert service.handle_result(diagnostic, reply) is True
    done = row(s, request)
    assert (done["status"], done["pan_deg"], done["tilt_deg"], done["zoom"]) == (
        "OK", Decimal("245.5"), -3, Decimal("4.2"),
    )  # fmt: skip
    # qos1 重发：库里已经收过，丢掉、不报错
    assert service.handle_result(diagnostic, reply) is False
