"""果园摄像头第 1 期 Task 2：迁移 121（收图表、收图账号、收图函数）。

前提：本机任务专用测试库已执行 120、121（.local/farm-dev/owner-dsn）。每个用例在一个事务里造数、结束整体回滚。
收图函数一律 SET ROLE huahai_camera_intake 调用。轮次用“昨天 09:00”（北京），结果不受跑测试的钟点影响。
只测主要约定。
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from test_orchard_camera_120_postgres import OWNER_DSN, _camera, _company, _insert, _refused, _view

BEIJING = timezone(timedelta(hours=8))
ROUND_AT = (datetime.now(BEIJING) - timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
INTAKE = "huahai_camera_intake"


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _as(c, role, function, *args, org=None):
    """以某个角色调一支 farm 函数；出错时由外层保存点恢复角色。"""
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(org or ""),))
    c.execute(f"SET LOCAL ROLE {role}")
    row = c.execute(f"SELECT farm.{function}({','.join(['%s'] * len(args))}) AS r", args).fetchone()
    c.execute("RESET ROLE")
    return row["r"]


def _item(**extra):
    return {
        "camera_no": 1,
        "preset": None,
        "kind": "DAY_ROUND",
        "round_at": ROUND_AT.isoformat(),
        "captured_at": (ROUND_AT + timedelta(seconds=41)).isoformat(),
        "byte_size": 512_345,
        "sha256": _sha("照片"),
        **extra,
    }


def _begin(world, *items, failures=(), grants=None, nonce=None):
    grants = [_sha(f"通行证{i}") for i in range(len(items))] if grants is None else grants
    nonce = nonce or uuid4().hex
    return _as(
        world.c,
        INTAKE,
        "camera_intake_begin",
        world.node,
        nonce,
        Jsonb(list(items)),
        Jsonb(list(failures)),
        grants,
    )


def _reason(world, **extra):
    """领一张改过的照片，返回被拒原因。"""
    (item,) = _begin(world, _item(**extra))["items"]
    assert item["state"] == "REJECTED"
    return item["reason"]


def _rows(world, table):
    return world.c.execute(
        f"SELECT * FROM farm.{table} WHERE organization_id=%s", (world.farm.org,)
    ).fetchall()


@pytest.fixture
def world():
    if not OWNER_DSN.exists():
        pytest.skip("未起本机专用测试库")
    with psycopg.connect(OWNER_DSN.read_text().strip(), row_factory=dict_row) as c:
        assert c.info.host == "127.0.0.1" and c.info.dbname == "huahai_farm_local_20261015"
        try:
            user = _insert(c, "farm.business_users", user_id=uuid4(), display_name="摄像头用例")["user_id"]
            farm, other = _company(c, user, "示例果园"), _company(c, user, "示例果园二")
            # 设备接口里的 node 是 iot.gateways.node_id，和 gateway_code 不是一回事
            node = "test-box-" + uuid4().hex[:12]
            c.execute("UPDATE iot.gateways SET node_id=%s WHERE gateway_id=%s", (node, farm.gateway))
            actor = _insert(c, "farm.business_users", display_name="系统任务")["user_id"]
            member = _insert(
                c,
                "farm.company_memberships",
                organization_id=farm.org,
                user_id=actor,
                role_code="FARMER",
                scope_mode="ALL_COMPANY",
            )["membership_id"]
            _insert(
                c,
                "farm.runtime_task_actors",
                organization_id=farm.org,
                actor_id=actor,
                membership_id=member,
            )
            bullet, ptz = _camera(c, farm), _camera(c, farm, slot_no=4, kind="PTZ")
            # 用例里的照片是昨天拍的，相机和视角要在那之前就有
            since = ROUND_AT - timedelta(days=1)
            c.execute(
                "UPDATE farm.cameras SET activated_at=%s WHERE gateway_id=%s",
                (since, farm.gateway),
            )
            first_view = _view(c, farm, bullet, created_at=since)["view_id"]
            for preset in (2, 1):
                _view(c, farm, ptz, preset_no=preset, created_at=since)
            yield SimpleNamespace(
                c=c,
                farm=farm,
                other=other,
                node=node,
                actor=actor,
                bullet=bullet,
                ptz=ptz,
                first_view=first_view,
            )
        finally:
            c.rollback()


def test_begin_upload_complete_once(world):
    c, node = world.c, world.node
    (item,) = _begin(world, _item())["items"]
    assert item["state"] == "UPLOAD"
    (round_,) = _rows(world, "camera_rounds")
    assert round_["scheduled_at"] == ROUND_AT and round_["ai_round"] is False
    assert len(round_["expected_views"]) == 3

    grant, upload = _sha("通行证0"), item["upload_id"]
    target = ("camera_intake_target", node, upload)
    _refused(c, psycopg.Error, "HUAI_REASON:GRANT_INVALID", _as, c, INTAKE, *target, _sha("错"))
    got = _as(c, INTAKE, *target, grant)
    assert (got["byte_size"], got["sha256"]) == (512_345, _sha("照片"))
    _refused(c, psycopg.Error, "HUAI_REASON:GRANT_INVALID", _as, c, INTAKE, *target, grant)

    done = _as(c, INTAKE, "camera_intake_complete", node, upload, 2560, 1440, _sha("缩略图"), 20_000)
    (photo,) = _rows(world, "camera_photos")
    assert str(photo["photo_id"]) == done["photo_id"] and photo["unit_id"] == world.farm.field
    assert [str(photo["asset_id"]), str(photo["thumb_asset_id"])] == [got["asset_id"], got["thumb_asset_id"]]
    assets = _rows(world, "media_assets")
    assert {(a["upload_purpose"], a["upload_state"], a["uploaded_by"]) for a in assets} == {
        ("CAMERA_PHOTO", "VERIFIED", world.actor),
        ("CAMERA_THUMB", "VERIFIED", world.actor),
    }
    (again,) = _begin(world, _item())["items"]
    assert again == {"state": "DONE", "upload_id": upload}
    # 视角刚改过，补传的旧照片仍记拍摄当时的版本
    _view(c, world.farm, world.bullet, name="改过的全景")
    (late,) = _begin(world, _item(sha256=_sha("补传")))["items"]
    views = {str(u["upload_id"]): u["view_id"] for u in _rows(world, "camera_uploads")}
    assert views[late["upload_id"]] == world.first_view

    plan = _as(c, INTAKE, "camera_intake_plan", node, uuid4().hex)
    assert [(x["slot_no"], x["kind"], x["presets"]) for x in plan["cameras"]] == [
        (1, "BULLET", []),
        (4, "PTZ", [1, 2]),
    ]
    assert plan["schedule"] == {
        "capture_hours": [7, 9, 11, 13, 15, 17],
        "capture_minutes": [420, 540, 660, 780, 900, 1020],
        "ai_hours": [11, 15],
        "night_start": "19:00",
        "night_end": "06:00",
    }
    version = plan.pop("plan_version")
    assert version == _sha(json.dumps(plan, sort_keys=True, separators=(",", ":")))
    # 没有启用视角的相机不进清单，盒子不会白拍
    _view(c, world.farm, world.bullet, active=False)
    plan = _as(c, INTAKE, "camera_intake_plan", node, uuid4().hex)
    assert [x["slot_no"] for x in plan["cameras"]] == [4]
    for preset in (1, 2):
        _view(c, world.farm, world.ptz, preset_no=preset, active=False)
    plan = _as(c, INTAKE, "camera_intake_plan", node, uuid4().hex)
    assert plan["cameras"] == [] and len(plan["plan_version"]) == 64


def test_rejections(world):
    c = world.c
    nonce = uuid4().hex
    _begin(world, _item(), nonce=nonce)
    _refused(c, psycopg.Error, "HUAI_REASON:NONCE_REPLAYED", _begin, world, _item(), nonce=nonce)
    too_many = [_item(sha256=_sha(str(i))) for i in range(21)]
    _refused(c, psycopg.Error, "HUAI_REASON:VALIDATION_FAILED", _begin, world, *too_many)
    _refused(c, psycopg.Error, "HUAI_REASON:VALIDATION_FAILED", _begin, world, _item(), grants=[])

    assert _reason(world, camera_no=4) == "UNKNOWN_VIEW"
    before_activation = (ROUND_AT - timedelta(days=2)).isoformat()
    assert _reason(world, round_at=before_activation, captured_at=before_activation) == "UNKNOWN_CAMERA"
    assert _reason(world, byte_size=3_000_001) == "TOO_LARGE"
    assert _reason(world, round_at=(ROUND_AT + timedelta(minutes=30)).isoformat()) == "BAD_ROUND"
    c.execute(
        "UPDATE farm.cameras SET status='REMOVED',removed_at=now() WHERE camera_id=%s",
        (world.bullet["camera_id"],),
    )
    assert _reason(world) == "UNKNOWN_CAMERA"
    c.execute("UPDATE iot.gateways SET auth_status='REVOKED' WHERE gateway_id=%s", (world.farm.gateway,))
    _refused(c, psycopg.Error, "HUAI_REASON:GATEWAY_NOT_IN_SERVICE", _begin, world, _item())


def test_failures_and_reject_and_privileges(world):
    c, farm = world.c, world.farm
    # 14:00 才启用的相机，不算进 9:00 那一轮
    later = _camera(c, farm, slot_no=2)["camera_id"]
    c.execute(
        "UPDATE farm.cameras SET activated_at=%s WHERE camera_id=%s", (ROUND_AT + timedelta(hours=5), later)
    )
    _view(c, farm, {"camera_id": later}, created_at=ROUND_AT - timedelta(days=1))
    failure = {"camera_no": 1, "preset": None, "round_at": ROUND_AT.isoformat(), "reason": "TIMEOUT"}
    for _ in range(2):
        assert _begin(world, failures=[failure])["failures_recorded"] == 1
    (round_,) = _rows(world, "camera_rounds")
    expected = {v["camera_id"] for v in round_["expected_views"]}
    assert expected == {str(world.bullet["camera_id"]), str(world.ptz["camera_id"])}
    (row,) = _rows(world, "camera_round_failures")
    assert (row["camera_id"], row["reason"]) == (world.bullet["camera_id"], "TIMEOUT")

    first = _begin(world, _item(), grants=[_sha("旧")])["items"][0]["upload_id"]
    # 还没传完又来领：换通行证，上传编号不变；旧通行证作废不了它
    assert _begin(world, _item(), grants=[_sha("新")])["items"][0]["upload_id"] == first
    _as(c, INTAKE, "camera_intake_reject", world.node, first, _sha("旧"), "TIMEOUT")
    assert [u["state"] for u in _rows(world, "camera_uploads")] == ["PENDING"]
    _as(c, INTAKE, "camera_intake_reject", world.node, first, _sha("新"), "SHA256_MISMATCH")
    (item,) = _begin(world, _item())["items"]
    assert item["state"] == "UPLOAD" and item["upload_id"] != first

    denied = psycopg.errors.InsufficientPrivilege

    def read_photos():
        c.execute(f"SET LOCAL ROLE {INTAKE}")
        c.execute("SELECT 1 FROM farm.camera_photos")

    _refused(c, denied, "camera_photos", read_photos)
    runtime = "huahai_farm_runtime"
    begin = ("camera_intake_begin", world.node, uuid4().hex, Jsonb([]), Jsonb([]), [])
    _refused(c, denied, "camera_intake_begin", _as, c, runtime, *begin, org=farm.org)

    ensure = "camera_round_ensure"
    created = _as(c, runtime, ensure, farm.gateway, ROUND_AT + timedelta(hours=2), org=farm.org)
    assert created == _as(c, runtime, ensure, farm.gateway, ROUND_AT + timedelta(hours=2), org=farm.org)
    assert [r["ai_round"] for r in _rows(world, "camera_rounds") if r["round_id"] == created] == [True]
    foreign = (ensure, world.other.gateway, ROUND_AT)
    _refused(c, psycopg.Error, "CAMERA_GATEWAY_INVALID", _as, c, runtime, *foreign, org=farm.org)
