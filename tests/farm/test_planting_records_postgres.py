"""第 4 期 Task 5：地块种植记录（公司侧：记、看、作废）。
只测主流程与权限安全：记一条看得到、作废后默认不列；同一命令编号返回同一条；
坏输入（非施肥/打药填用料、将来时间、超过 30 天、别的地块的照片、塘口）422；
只能看的人不能记，不是本人也不是管理员不能作废，看不到地块 404。
前提：本地专用测试库（已执行到 next/099）。101 可重复执行：
本模块开始时用属主连接在共享测试库上执行一次 101。"""

import hashlib
import io
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import field_scene
import psycopg
import pytest
from field_scene import make_field
from people_scene import OWNER_DSN, command, data, error, new_phone
from people_scene import scene as base_scene  # noqa: F401

ROOT = OWNER_DSN.parents[2]
# 两次提交同一命令要内容一致：默认发生时间取模块加载时的整点前一小时（不晚于现在、不早于 30 天前）
DEFAULT_AT = (datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)).isoformat()


@pytest.fixture(scope="module", autouse=True)
def migration_101():
    if not OWNER_DSN.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(OWNER_DSN.read_text().strip(), autocommit=True) as c:
        c.execute((ROOT / "sql/baseline/next/101_planting_records.sql").read_text())


@pytest.fixture
def scene(base_scene):  # noqa: F811
    s = base_scene
    s.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    return SimpleNamespace(s=s, ids=s.ids, owner=_client(s, "超管"), pond=s.ids.units["east"][0])


def _client(s, name):
    client = s.client(name)
    client.org = str(s.ids.org)  # 帮手拼路径用
    return client


def member_with(scene, permissions, *, units):
    """field_scene.member_with 建的成员，补上 client.org（帮手拼路径用）。"""
    client = field_scene.member_with(scene, permissions, units=units)
    client.org = str(scene.s.ids.org)
    return client


def field_photo(scene, unit):
    """照现场照片的上传：上传票据 → 传图 → 完成 → 登记照片并归到 unit。返回 photo_id。"""
    from PIL import Image

    raw_io = io.BytesIO()
    Image.new("RGB", (4, 4), (40, 120, 60)).save(raw_io, format="PNG")
    raw = raw_io.getvalue()
    sha = hashlib.sha256(raw).hexdigest()
    client, path = scene.owner, scene.s.path
    ticket = data(client.post(path("/media/upload-tickets"), json={
        "client_asset_id": str(uuid4()), "purpose": "PHOTO", "content_type": "image/png",
        "byte_size": len(raw), "sha256": sha,
    }), 201)
    put = client.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"})
    assert put.status_code == 200
    data(client.post(path(f"/media/{ticket['asset_id']}/complete"), json=command(sha256=sha)))
    photo = data(client.post(path("/photos"), json=command(
        asset_id=ticket["asset_id"], capture_kind="CAMERA", capture_at=DEFAULT_AT, time_source="DEVICE",
        latitude=30.1, longitude=120.1, coordinate_system="WGS84", accuracy_m="5", note="地头",
        unit_id=unit,
    )), 201)
    return photo["photo_id"]


def url(unit, suffix=""):
    return f"/units/{unit}/planting-records{suffix}"


def post_record(client, unit, *, record_type, client_command_id=None, occurred_at=None, **values):
    body = {"client_command_id": client_command_id or str(uuid4()), "record_type": record_type,
            "occurred_at": occurred_at or DEFAULT_AT, **values}
    return client.post(_org_path(client, url(unit)), json=body)


def list_records(client, unit, *, include_voided=False):
    query = "?include_voided=true" if include_voided else ""
    return client.get(_org_path(client, url(unit) + query))


def void_record(client, unit, record_id):
    return client.post(_org_path(client, url(unit, f"/{record_id}/void")))


def _org_path(client, path):
    return f"/api/iot/farm/v1/organizations/{client.org}{path}"


def minutes_from_now(n):
    return (datetime.now(UTC) + timedelta(minutes=n)).isoformat()


def days_ago(n):
    return (datetime.now(UTC) - timedelta(days=n)).isoformat()


def test_create_list_void(scene):
    field = make_field(scene)
    photo = field_photo(scene, field)
    made = data(post_record(scene.owner, field, record_type="FERTILIZE", note="追肥",
                            material_name="复合肥", material_amount="25 公斤", photo_ids=[photo]))
    assert made["type_label"] == "施肥" and made["photos"] == [{"photo_id": photo}]
    assert (made["unit_id"], made["recorder_name"], made["voided"]) == (field, "超管", False)
    assert [i["record_id"] for i in data(list_records(scene.owner, field))["items"]] == [made["record_id"]]
    voided = data(void_record(scene.owner, field, made["record_id"]))
    assert voided["voided"] is True
    # 已作废的再作废原样返回
    assert data(void_record(scene.owner, field, made["record_id"])) == voided
    assert voided["can_void"] is False  # 已作废的不再给“作废”
    assert data(list_records(scene.owner, field))["items"] == []
    assert data(list_records(scene.owner, field, include_voided=True))["items"][0]["voided"] is True


def test_numbered_pages_by_type(scene):
    field = make_field(scene)
    for record_type in ("IRRIGATE", "PATROL", "PATROL"):
        data(post_record(scene.owner, field, record_type=record_type))

    def page(query):
        return data(scene.owner.get(_org_path(scene.owner, url(field, query))))

    first, rest = page("?offset=0&limit=2"), page("?offset=2&limit=2")
    assert first["total"] == rest["total"] == 3 and first["next_cursor"] is None
    assert len({r["record_id"] for r in first["items"] + rest["items"]}) == 3
    assert page("?offset=0&record_type=PATROL")["total"] == 2
    assert page("?offset=0&date_to=2020-01-01")["total"] == 0
    assert "total" not in page("?limit=2")


def test_same_command_id_returns_same_record(scene):
    field = make_field(scene)
    cid = str(uuid4())
    first = data(post_record(scene.owner, field, record_type="PATROL", client_command_id=cid))
    assert data(post_record(scene.owner, field, record_type="PATROL", client_command_id=cid)) == first
    # 同一命令编号换了内容：拒绝
    error(post_record(scene.owner, field, record_type="PRUNE", client_command_id=cid), 409)


def test_rejects_bad_input(scene):
    field, other = make_field(scene), make_field(scene, name="龙眼一区")
    error(post_record(scene.owner, field, record_type="PATROL", material_name="复合肥"), 422)
    error(post_record(scene.owner, field, record_type="PATROL", occurred_at=minutes_from_now(30)), 422)
    error(post_record(scene.owner, field, record_type="PATROL", occurred_at=days_ago(31)), 422)
    error(post_record(scene.owner, field, record_type="PATROL", photo_ids=[field_photo(scene, other)]), 422)
    error(post_record(scene.owner, scene.pond, record_type="PATROL"), 422)


def test_permissions(scene):
    field = make_field(scene)
    viewer = member_with(scene, ["production.read"], units=[field])
    error(post_record(viewer, field, record_type="PATROL"), 403)
    made = data(post_record(scene.owner, field, record_type="PATROL"))
    assert [i["record_id"] for i in data(list_records(viewer, field))["items"]] == [made["record_id"]]
    recorder = member_with(scene, ["production.read", "production.observation"], units=[field])
    error(void_record(recorder, field, made["record_id"]), 403)    # 不是本人、也不是管理员
    own = data(post_record(recorder, field, record_type="IRRIGATE"))
    # can_void 与作废的判断一致：本人或管理员、有记录权限、没作废
    assert own["can_void"] is True and made["can_void"] is True
    flags = lambda client: {i["record_id"]: i["can_void"] for i in data(list_records(client, field))["items"]}  # noqa: E731
    assert flags(recorder) == {made["record_id"]: False, own["record_id"]: True}
    assert flags(viewer) == {made["record_id"]: False, own["record_id"]: False}  # 只能看的人
    assert flags(scene.owner) == {made["record_id"]: True, own["record_id"]: True}  # 管理员
    assert data(void_record(recorder, field, own["record_id"]))["voided"] is True  # 本人可以作废
    stranger = member_with(scene, ["production.read", "production.observation"],
                           units=[make_field(scene, name="沉香一区")])
    error(list_records(stranger, field), 404)


def test_tampered_cursor_is_422(scene):
    import base64
    import json

    field = make_field(scene)
    data(post_record(scene.owner, field, record_type="PATROL"))
    for raw in ([1, 2], ["2026-12-01T00:00:00+00:00", 5], {"a": 1}, "x"):
        cursor = base64.urlsafe_b64encode(json.dumps(raw).encode()).decode().rstrip("=")
        got = scene.owner.get(_org_path(scene.owner, url(field, f"?cursor={cursor}")))
        assert got.status_code == 422, (raw, got.text)
