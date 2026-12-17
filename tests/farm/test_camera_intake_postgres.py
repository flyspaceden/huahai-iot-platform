"""果园摄像头第 1 期 Task 4：收图服务连库走通一张照片。

前提：本机任务专用测试库已执行 120、121（.local/farm-dev/owner-dsn）。收图服务每次调用各开一个连接，
所以造的数据要提交；用例结束按本用例的公司 / 基地 / 盒子清掉。收图函数一律以 huahai_camera_intake 的权限调用。
"""

import hashlib
import io
import json
import shutil
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg import sql
from psycopg.rows import dict_row
from test_orchard_camera_120_postgres import OWNER_DSN, _camera, _company, _insert, _view

from huahai_iot.config_control_service import FileControlKeyVault
from huahai_iot_farm.camera_intake_app import MIN_FREE_BYTES, create_camera_intake_app
from huahai_iot_farm.camera_intake_repository import CameraIntakeRepository
from huahai_iot_farm.camera_signing import sign

KEY = bytes(range(32))
BEIJING = timezone(timedelta(hours=8))
ROUND_AT = (datetime.now(BEIJING) - timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)


def _owner():
    return psycopg.connect(OWNER_DSN.read_text().strip(), row_factory=dict_row)


def _intake():
    connection = psycopg.connect(OWNER_DSN.read_text().strip())
    connection.execute("SET ROLE huahai_camera_intake")
    return connection


def _clean(farm, users):
    """按本用例的公司、基地、盒子、人清掉（历史表只追加，所以先关触发器）。"""
    owned = {
        "organization_id": [farm.org],
        "station_id": [farm.station],
        "gateway_id": [farm.gateway],
        "user_id": users,
    }
    with _owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        columns = c.execute(
            "SELECT n.nspname, r.relname, a.attname FROM pg_class r "
            "JOIN pg_namespace n ON n.oid=r.relnamespace "
            "JOIN pg_attribute a ON a.attrelid=r.oid AND NOT a.attisdropped AND a.atttypid='uuid'::regtype "
            "WHERE r.relkind IN ('r','p') AND NOT r.relispartition AND n.nspname IN ('farm','iot','iam') "
            "AND a.attname=ANY(%s)",
            (list(owned),),
        ).fetchall()
        for row in columns:
            table = sql.Identifier(row["nspname"], row["relname"])
            query = sql.SQL("DELETE FROM {} WHERE {}=ANY(%s)").format(table, sql.Identifier(row["attname"]))
            c.execute(query, (owned[row["attname"]],))


@pytest.fixture
def scene(tmp_path, monkeypatch):
    if not OWNER_DSN.exists():
        pytest.skip("未起本机专用测试库")
    # 固定剩余空间，结果不受本机磁盘影响
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=MIN_FREE_BYTES))
    with _owner() as c:
        assert c.info.host == "127.0.0.1" and c.info.dbname == "huahai_farm_local_20261015"
        user = _insert(c, "farm.business_users", user_id=uuid4(), display_name="摄像头用例")["user_id"]
        farm = _company(c, user, "示例果园")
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
        _insert(c, "farm.runtime_task_actors", organization_id=farm.org, actor_id=actor, membership_id=member)
        bullet, ptz = _camera(c, farm), _camera(c, farm, slot_no=4, kind="PTZ")
        # 照片按拍摄时间找当时的相机和视角，用例拍的是昨天，所以都设早一些
        c.execute(
            "UPDATE farm.cameras SET activated_at=now()-interval '9 days' WHERE gateway_id=%s",
            (farm.gateway,),
        )
        earlier = datetime.now(BEIJING) - timedelta(days=8)
        _view(c, farm, bullet, created_at=earlier)
        for preset in (2, 1):
            _view(c, farm, ptz, preset_no=preset, created_at=earlier)
    try:
        keys, photos = tmp_path / "keys", tmp_path / "photos"
        keys.mkdir(mode=0o700)
        photos.mkdir(mode=0o750)
        (keys / f"{node}.key").write_text(KEY.hex())
        (keys / f"{node}.key").chmod(0o600)
        app = create_camera_intake_app(
            CameraIntakeRepository(_intake), key_vault=FileControlKeyVault(keys), storage_root=photos
        )
        with TestClient(app) as client:
            yield SimpleNamespace(client=client, farm=farm, node=node, photos=photos)
    finally:
        _clean(farm, [user, actor])


def _signed(scene, method, name, payload=None):
    path = f"/api/iot/control/v1/devices/{scene.node}/{name}"
    body = b"" if payload is None else json.dumps(payload).encode()
    signed_at, nonce = int(time.time() * 1000), uuid4().hex
    headers = {
        "X-HH-Signed-At": str(signed_at),
        "X-HH-Nonce": nonce,
        "X-HH-Signature": sign(KEY, method, path, scene.node, signed_at, nonce, body),
    }
    response = scene.client.request(method, path, content=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_end_to_end_one_photo_and_duplicate(scene):
    out = io.BytesIO()
    Image.new("RGB", (1280, 720), (40, 120, 60)).save(out, format="JPEG")
    photo = out.getvalue()
    item = {
        "camera_no": 1,
        "preset": None,
        "kind": "DAY_ROUND",
        "round_at": ROUND_AT.isoformat(),
        "captured_at": (ROUND_AT + timedelta(seconds=41)).isoformat(),
        "byte_size": len(photo),
        "sha256": hashlib.sha256(photo).hexdigest(),
    }
    request = {"items": [item], "failures": []}

    def put(upload, content):
        return scene.client.put(
            f"/api/iot/control/v1/devices/{scene.node}/camera-uploads/{upload['upload_id']}/content",
            content=content,
            headers={"Authorization": f"Bearer {upload['grant']}", "Content-Type": "image/jpeg"},
        )

    # 传到一半：这张单作废，再领给新的上传编号
    (first,) = _signed(scene, "POST", "camera-uploads", request)["items"]
    broken = put(first, photo[:100])
    assert (broken.status_code, broken.json()["error"]["reason_code"]) == (422, "SIZE_MISMATCH")
    assert list(scene.photos.iterdir()) == []
    (upload,) = _signed(scene, "POST", "camera-uploads", request)["items"]
    assert upload["state"] == "UPLOAD" and upload["upload_id"] != first["upload_id"]
    assert put(upload, photo).status_code == 204

    with _owner() as c:
        (row,) = c.execute(
            "SELECT * FROM farm.camera_photos WHERE organization_id=%s", (scene.farm.org,)
        ).fetchall()
    assert (row["width"], row["height"], row["unit_id"]) == (1280, 720, scene.farm.field)
    stored = {str(row["asset_id"]), str(row["thumb_asset_id"])}
    assert {path.name for path in scene.photos.iterdir()} == stored

    (again,) = _signed(scene, "POST", "camera-uploads", request)["items"]
    assert again == {"state": "DONE", "upload_id": upload["upload_id"]}

    plan = _signed(scene, "GET", "camera-plan")
    assert [(x["slot_no"], x["presets"]) for x in plan["cameras"]] == [(1, []), (4, [1, 2])]
