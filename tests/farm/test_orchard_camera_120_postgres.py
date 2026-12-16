"""果园摄像头第 1 期 Task 1：迁移 120（相机、视角、样本树、拍照计划、文件用途）。

前提：本机任务专用测试库已执行 120（.local/farm-dev/owner-dsn）。每个用例在一个事务里造数、结束整体回滚，
库里不留数据（视角只追加，删不掉）。属主造公司 / 基地 / 盒子，SET ROLE 成运行账号验证行级安全、约束和授权。
只测主要约定。
"""

from datetime import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

OWNER_DSN = Path(__file__).resolve().parents[2] / ".local/farm-dev/owner-dsn"


def _insert(c, table, **values):
    cols = ",".join(values)
    marks = ",".join(["%s"] * len(values))
    return c.execute(
        f"INSERT INTO {table}({cols}) VALUES({marks}) RETURNING *", list(values.values())
    ).fetchone()


def _company(c, user, name):
    """一家公司：1 个在用基地、1 块地、1 口塘、1 台在用盒子。"""
    org = _insert(c, "iot.organizations", name=name)["organization_id"]
    c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    tag = uuid4().hex[:12]
    station = _insert(
        c,
        "iot.stations",
        organization_id=org,
        station_code="CAM-" + tag,
        name="示例基地",
        station_type="CROP",
    )["station_id"]
    c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
    group = _insert(c, "farm.management_groups", organization_id=org, station_id=station, name="示例组")[
        "group_id"
    ]
    units = {
        kind: _insert(
            c,
            "farm.production_units",
            organization_id=org,
            station_id=station,
            group_id=group,
            unit_type=kind,
            name=kind,
        )["unit_id"]
        for kind in ("FIELD", "POND")
    }
    gateway = _insert(
        c,
        "iot.gateways",
        station_id=station,
        gateway_code="test-node-" + tag,
        node_id="test-node-" + tag,
        serial_no="test-serial-" + tag,
        display_name="中间杆盒子",
    )["gateway_id"]
    c.execute(
        "INSERT INTO iot.gateway_credentials(gateway_id,version_no,credential_hash,hash_key_version) "
        "VALUES(%s,1,%s,'test')",
        (gateway, uuid4().hex * 2),
    )
    c.execute("UPDATE iot.gateways SET auth_status='ACTIVE' WHERE gateway_id=%s", (gateway,))
    return SimpleNamespace(
        org=org,
        station=station,
        gateway=gateway,
        code="test-node-" + tag,
        field=units["FIELD"],
        pond=units["POND"],
        user=user,
    )


def _camera(c, farm, slot_no=1, kind="BULLET"):
    return _insert(
        c,
        "farm.cameras",
        organization_id=farm.org,
        station_id=farm.station,
        gateway_id=farm.gateway,
        slot_no=slot_no,
        kind=kind,
        model="示例型号",
        lan_address=f"192.168.1.10{slot_no}",
        created_by=farm.user,
        updated_by=farm.user,
    )


def _view(c, farm, camera, **extra):
    values = {
        "organization_id": farm.org,
        "camera_id": camera["camera_id"],
        "preset_no": None,
        "unit_id": farm.field,
        "purpose": "PANORAMA",
        "sample_tree_id": None,
        "name": "全景",
        "created_by": farm.user,
        **extra,
    }
    return _insert(c, "farm.camera_views", **values)


def _as_runtime(c, farm):
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(farm.org),))


def _refused(c, error, match, run, *args, **kwargs):
    with pytest.raises(error, match=match), c.transaction():
        run(*args, **kwargs)


@pytest.fixture
def world():
    if not OWNER_DSN.exists():
        pytest.skip("未起本机专用测试库")
    with psycopg.connect(OWNER_DSN.read_text().strip(), row_factory=dict_row) as c:
        assert c.info.host == "127.0.0.1" and c.info.dbname == "huahai_farm_local_20261015"
        try:
            user = _insert(c, "farm.business_users", user_id=uuid4(), display_name="摄像头用例")["user_id"]
            yield SimpleNamespace(
                c=c, mine=_company(c, user, "示例果园"), other=_company(c, user, "示例果园二"), user=user
            )
        finally:
            c.rollback()


def test_runtime_registers_camera_view_and_tree(world):
    c, farm = world.c, world.mine
    _as_runtime(c, farm)
    bullet = _camera(c, farm)
    assert bullet["status"] == "ACTIVE" and bullet["version"] == 1
    _refused(c, psycopg.errors.UniqueViolation, "cameras_active_slot", _camera, c, farm)

    tree = _insert(
        c,
        "farm.sample_trees",
        organization_id=farm.org,
        unit_id=farm.field,
        code="S01",
        name="一号树",
        created_by=world.user,
        updated_by=world.user,
    )["tree_id"]
    ptz = _camera(c, farm, slot_no=4, kind="PTZ")
    closeup = {"preset_no": 3, "purpose": "TREE", "name": "S01 特写"}
    assert _view(c, farm, ptz, sample_tree_id=tree, **closeup)["active"] is True
    _refused(c, psycopg.errors.CheckViolation, "camera_views_tree_check", _view, c, farm, ptz, **closeup)
    _refused(
        c, psycopg.errors.CheckViolation, "CAMERA_VIEW_PRESET_INVALID", _view, c, farm, bullet, preset_no=3
    )
    _refused(
        c,
        psycopg.errors.CheckViolation,
        "CAMERA_VIEW_UNIT_INVALID",
        _view,
        c,
        farm,
        bullet,
        unit_id=farm.pond,
    )


def test_views_append_only_and_other_company_invisible(world):
    c, farm, other = world.c, world.mine, world.other
    _view(c, farm, _camera(c, farm))
    _camera(c, other)
    # 属主也改不了、删不掉视角
    for sql in ("UPDATE farm.camera_views SET name='改名'", "DELETE FROM farm.camera_views"):
        _refused(c, psycopg.errors.RaiseException, "immutable history", c.execute, sql)

    _as_runtime(c, farm)
    _refused(c, psycopg.errors.InsufficientPrivilege, "cameras", c.execute, "DELETE FROM farm.cameras")
    count = "SELECT count(*) AS n FROM farm.cameras WHERE organization_id=%s"
    assert c.execute(count, (farm.org,)).fetchone()["n"] == 1
    assert c.execute(count, (other.org,)).fetchone()["n"] == 0
    boxes = "SELECT * FROM farm.camera_station_gateways(%s)"
    assert c.execute(boxes, (farm.station,)).fetchall() == [
        {
            "gateway_id": farm.gateway,
            "gateway_code": farm.code,
            "display_name": "中间杆盒子",
            "auth_status": "ACTIVE",
        }
    ]
    assert c.execute(boxes, (other.station,)).fetchall() == []


def test_schedule_checks_and_purposes(world):
    c, farm = world.c, world.mine
    for purpose in ("CAMERA_PHOTO", "CAMERA_THUMB", "SAMPLE_TREE_PHOTO", "KOI_MONTHLY_REPORT"):
        _insert(
            c,
            "farm.media_assets",
            organization_id=farm.org,
            uploaded_by=world.user,
            client_asset_id=uuid4(),
            content_type="image/jpeg",
            byte_size=1000,
            upload_purpose=purpose,
        )

    _as_runtime(c, farm)
    base = {"gateway_id": farm.gateway, "organization_id": farm.org, "updated_by": world.user}
    _refused(
        c,
        psycopg.errors.CheckViolation,
        "camera_schedules_ai_hours_check",
        _insert,
        c,
        "farm.camera_schedules",
        **base,
        capture_hours=[7, 9],
        ai_hours=[8],
    )
    # 别家盒子：主键只有 gateway_id，写进去会占住那家的位置
    _refused(
        c,
        psycopg.errors.CheckViolation,
        "CAMERA_GATEWAY_INVALID",
        _insert,
        c,
        "farm.camera_schedules",
        **{**base, "gateway_id": world.other.gateway},
    )
    row = _insert(c, "farm.camera_schedules", **base)
    assert (row["capture_hours"], row["ai_hours"]) == ([7, 9, 11, 13, 15, 17], [11, 15])
    assert (row["night_start"], row["night_end"], row["version"]) == (time(19), time(6), 1)
