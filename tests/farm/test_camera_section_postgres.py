"""果园摄像头第 1 期 Task 6：摄像头分区读取、历史照片和看图权限（真 HTTP + 运行账号）。
前提：本机专用测试库已执行迁移 120、121。照片、轮次用属主账号直接插（产品里只有收图函数能写）。"""

from datetime import datetime, time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from field_scene import make_field
from people_scene import PREFIX, command, data, error, new_phone, owner
from people_scene import scene as base_scene  # noqa: F401
from psycopg.types.json import Jsonb
from test_camera_registry_postgres import camera, make_box

from huahai_iot_farm import camera_section, production
from huahai_iot_farm.camera_section import BEIJING
from huahai_iot_farm.repository import FarmError

NOON = datetime.combine(datetime.now(BEIJING).date(), time(12, 30), BEIJING)


def at(hour, second=0):
    return NOON.replace(hour=hour, minute=0, second=second)


def insert(table, key, **values):
    with owner() as c:
        return str(c.execute(
            f"INSERT INTO farm.{table}({','.join(values)}) VALUES({','.join(['%s'] * len(values))}) "
            f"RETURNING {key}", list(values.values()),
        ).fetchone()[key])


@pytest.fixture
def s(base_scene, tmp_path, monkeypatch):  # noqa: F811
    b = base_scene
    b.person("东平场长", "MANAGER", phone=new_phone(), scopes=[("station", b.ids.east)])
    monkeypatch.setattr(camera_section, "current_time", lambda: NOON)
    b.app.state.farm_service.camera_storage_root = tmp_path / "camera"
    (tmp_path / "camera").mkdir(mode=0o750)
    field, box, manager = make_field(b, name="龙眼园"), make_box(b.ids.east), b.client("东平场长")

    def url(path, unit=field):
        return b.path(f"/units/{unit}/{path}")

    def add(slot, kind="BULLET"):
        return data(manager.post(url("cameras"), json=camera(box, slot_no=slot, kind=kind)))["camera_id"]

    def view(camera_id, name, preset=None, unit=field, **extra):
        return data(manager.post(url("camera-views", unit), json=command(**{
            "camera_id": camera_id, "preset_no": preset, "purpose": "PANORAMA", "name": name, **extra})))

    def rounds(scheduled_at, views):
        return insert("camera_rounds", "round_id", organization_id=b.ids.org, gateway_id=box,
                      scheduled_at=scheduled_at, ai_round=scheduled_at.hour in (11, 15),
                      expected_views=Jsonb([{"camera_id": v["camera_id"], "preset_no": v["preset_no"],
                                             "view_id": v["view_id"], "unit_id": field} for v in views]))

    def photo(view_row, captured_at, round_id=None, unit=field):
        """一张照片和缩略图（资产行、照片行、文件），返回 {photo_id, asset_id, thumb_asset_id}。"""
        assets = [insert("media_assets", "asset_id", organization_id=b.ids.org,
                         uploaded_by=b.ids.people["东平场长"], client_asset_id=uuid4(),
                         content_type="image/jpeg", byte_size=10, upload_state="VERIFIED",
                         upload_purpose=purpose) for purpose in ("CAMERA_PHOTO", "CAMERA_THUMB")]
        for asset in assets:
            (tmp_path / "camera" / asset).write_bytes(b"\xff\xd8\xff" + asset.encode())
        photo_id = insert("camera_photos", "photo_id", organization_id=b.ids.org, gateway_id=box,
                          camera_id=view_row["camera_id"], view_id=view_row["view_id"], unit_id=unit,
                          round_id=round_id, kind="DAY_ROUND" if round_id else "INTRUSION",
                          captured_at=captured_at, asset_id=assets[0], thumb_asset_id=assets[1],
                          sha256="a" * 64, width=640, height=360)
        return {"photo_id": photo_id, "asset_id": assets[0], "thumb_asset_id": assets[1]}

    return SimpleNamespace(s=b, ids=b.ids, url=url, field=field, box=box, manager=manager, add=add,
                           view=view, rounds=rounds, photo=photo)


def test_section_shows_views_rounds_and_offline(s):
    one, two, fresh, ptz = s.add(1), s.add(2), s.add(3), s.add(4, "PTZ")
    old = s.view(one, "旧名")
    a, b, c = s.view(one, "北全景"), s.view(two, "南全景"), s.view(ptz, "球机三号位", 3)
    seven = s.rounds(at(7), [old, b, c])  # 建轮次之后改过名，照片仍算收到
    s.rounds(at(9), [a, b, c])
    s.rounds(at(11), [a, b, c])
    s.rounds(at(8), [])  # 应到为 0 的轮次不显示
    s.photo(a, at(7, 20), seven)
    s.photo(a, at(7, 30), seven)  # 同一视角两张只算一张
    s.photo(c, at(7, 50), seven)
    newest = s.photo(a, at(8))
    insert("camera_round_failures", "failure_id", organization_id=s.ids.org, round_id=seven, camera_id=two,
           reason="TIMEOUT")

    got = data(s.manager.get(s.url("cameras")))
    assert got["unit"] == {"unit_id": s.field, "name": "龙眼园", "station_id": s.ids.east}
    assert got["can_edit"] is True and got["sample_trees"] == []
    assert got["can_view_evidence"] is False  # 场长不是公司负责人
    (box,) = got["boxes"]
    assert (box["gateway_id"], box["name"], box["auth_status"]) == (s.box, "中间杆盒子", "ACTIVE")
    assert box["schedule"] is None
    # 三号相机刚登记，轮次里没有它，不算掉线
    assert {x["camera_id"]: x["offline"] for x in box["cameras"]} == {
        one: False, two: True, fresh: False, ptz: False}
    assert datetime.fromisoformat(box["cameras"][0]["last_photo_at"]) == at(8)
    miss = {"camera_no": 2, "preset_no": None, "reason": "TIMEOUT"}
    first, second, third = box["rounds_today"]
    assert first == {"scheduled_at": at(7).isoformat(), "ai_round": False, "expected": 3, "received": 2,
                     "state": "PARTIAL", "missing": [miss]}
    assert (second["state"], second["received"], len(second["missing"])) == ("NOT_RECEIVED", 0, 3)
    assert (third["state"], third["ai_round"]) == ("WAITING", True)
    views = {v["name"]: v for v in got["views"]}
    assert set(views) == {"北全景", "南全景", "球机三号位"}
    latest = views["北全景"]["latest"]
    assert datetime.fromisoformat(latest.pop("captured_at")) == at(8) and latest == newest
    assert views["南全景"]["latest"] is None
    assert (views["球机三号位"]["camera_no"], views["球机三号位"]["preset_no"]) == (4, 3)

    # 删掉一号相机：照片墙没有它，当天轮次也不再算它；别的照旧
    camera = next(x for x in box["cameras"] if x["camera_id"] == one)
    data(s.manager.put(s.url(f"cameras/{one}"), json=command(
        expected_version=camera["version"], model="示例枪机", lan_address="192.168.50.101", status="REMOVED")))
    got = data(s.manager.get(s.url("cameras")))
    assert {v["name"] for v in got["views"]} == {"南全景", "球机三号位"}
    first = got["boxes"][0]["rounds_today"][0]
    assert (first["expected"], first["received"], first["missing"]) == (2, 1, [miss])


def test_history_pages_without_gaps_and_stays_with_its_field(s):
    ptz = s.add(4, "PTZ")
    view = s.view(ptz, "三号位", 3)
    # 同一时刻 3 张，一页 2 张；别的预置位不混进来
    expected = {s.photo(view, at(3))["photo_id"] for _ in range(3)} | {s.photo(view, at(2))["photo_id"]}
    s.photo(s.view(ptz, "四号位", 4), at(3))
    query, seen = {"camera_id": ptz, "preset_no": 3, "limit": 2}, []
    while True:
        page = data(s.manager.get(s.url("camera-photos"), params=query))
        seen += [item["photo_id"] for item in page["items"]]
        assert all(item["ai"] is None for item in page["items"])  # 闯入照片不交给 AI
        if not page["next_before"]:
            break
        query["before"] = page["next_before"]
    assert len(seen) == 4 and set(seen) == expected
    bad = s.manager.get(s.url("camera-photos"), params={**query, "before": "x"})
    assert error(bad, 422) == "VALIDATION_FAILED"
    # 视角改对着乙地：甲地的旧照片不给乙地看
    other = make_field(s.s, name="乙地")
    s.view(ptz, "三号位", 3, unit=other)
    (moved,) = data(s.manager.get(s.url("cameras", other)))["views"]
    assert moved["latest"] is None
    assert data(s.manager.get(s.url("camera-photos", other), params={"camera_id": ptz, "preset_no": 3})) == {
        "items": [], "next_before": None, "adjustments": []}


def test_photo_download_only_for_people_who_can_see_the_unit(s):
    b = s.s
    photo = s.photo(s.view(s.add(1), "全景"), at(8))
    b.person("只管塘的人", "MANAGER", phone=new_phone(), scopes=[("unit", s.ids.units["east"][0])])
    outsider = b.client("只管塘的人")
    tree = insert("media_assets", "asset_id", organization_id=s.ids.org, content_type="image/jpeg",
                  uploaded_by=s.ids.people["只管塘的人"], client_asset_id=uuid4(), byte_size=10,
                  upload_state="VERIFIED", upload_purpose="SAMPLE_TREE_PHOTO")

    def access(client, asset):
        return client.post(b.path(f"/media/{asset}/access-url"), json={"purpose": "VIEW"})

    for asset in (photo["asset_id"], photo["thumb_asset_id"]):
        grant = data(access(s.manager, asset))
        assert s.manager.get(grant["url"], headers=grant["headers"]).content == (
            b"\xff\xd8\xff" + asset.encode())
        assert error(access(outsider, asset), 404) == "RESOURCE_NOT_FOUND"
    assert outsider.get(s.url("cameras")).status_code == 404
    assert outsider.get(s.url("camera-photos"), params={"camera_id": str(uuid4())}).status_code == 404

    # 样本树照片：没挂到树上只有上传者能看；挂上后按树所在地块
    assert access(outsider, tree).status_code == 200 and access(s.manager, tree).status_code == 404
    new_tree = {"code": "S01", "name": "一号树", "location_asset_id": tree}
    # 自己看不到的照片不能挂到自己的树上，否则知道编号就能看到
    refused = s.manager.post(s.url("sample-trees"), json=command(**new_tree))
    assert error(refused, 422) == "SAMPLE_TREE_PHOTO_INVALID"
    b.person("龙眼园场长", "MANAGER", phone=new_phone(), scopes=[("unit", s.field)])
    with owner() as c:  # 换成龙眼园场长上传的
        c.execute("UPDATE farm.media_assets SET uploaded_by=%s WHERE asset_id=%s",
                  (s.ids.people["龙眼园场长"], tree))
    data(b.client("龙眼园场长").post(s.url("sample-trees"), json=command(**new_tree)))
    assert access(outsider, tree).status_code == 404 and access(s.manager, tree).status_code == 200

    # 摄像头照片、缩略图、样本树照片都不能挂成生产记录附件
    service = b.app.state.farm_service
    for asset in (photo["asset_id"], photo["thumb_asset_id"], tree):
        with pytest.raises(FarmError) as caught:
            service.repository.run(s.ids.people["龙眼园场长"], s.ids.org,
                                   lambda tx, asset=asset: production.assert_asset(tx, asset))
        assert caught.value.code == "DEPENDENCY_NOT_READY"

    # 照片目录没配或不存在：明确报错，不是 500；恢复后不用重启就能看
    root = service.camera_storage_root
    grant = data(access(s.manager, photo["asset_id"]))
    for missing in (None, root / "missing"):
        service.camera_storage_root = missing
        refused = s.manager.get(grant["url"], headers=grant["headers"])
        assert error(refused, 503) == "CAMERA_STORAGE_UNAVAILABLE"
    service.camera_storage_root = root
    assert s.manager.get(grant["url"], headers=grant["headers"]).status_code == 200

    # 别家公司的人：从自己公司、从这家公司都拿不到
    org = uuid4()
    with owner() as c:
        c.execute("INSERT INTO iot.organizations(organization_id,name) VALUES(%s,'示例果园二')", (org,))
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
    mine, s.ids.org = s.ids.org, org
    b.person("别家负责人", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    stranger = b.client("别家负责人")
    s.ids.org = mine
    foreign = f"{PREFIX}/organizations/{org}/media/{photo['asset_id']}/access-url"
    assert error(stranger.post(foreign, json={"purpose": "VIEW"}), 404) == "RESOURCE_NOT_FOUND"
    assert access(stranger, photo["asset_id"]).status_code in (403, 404)


# 下面是纯规则（不连库）：盒子报了失败就不等；最近有新照片就不算掉线
FIVE = 5


def test_round_state_all_failed_not_waiting():
    assert camera_section.round_state(FIVE, 0, at(12), at(12).replace(minute=1), 0) == "NOT_RECEIVED"


def test_round_state_partial_with_failures_not_waiting():
    assert camera_section.round_state(FIVE, 2, at(12), at(12).replace(minute=1), 0) == "PARTIAL"


def test_round_state_unreported_still_waits():
    assert camera_section.round_state(FIVE, 2, at(12), at(13), 3) == "WAITING"


def _round(hour, cameras, photos):
    return {"scheduled_at": at(hour), "expected_cameras": set(cameras), "photo_cameras": set(photos)}


CAM = uuid4()


def test_camera_back_online_with_fresh_photo():
    rounds = [_round(7, [str(CAM)], []), _round(9, [str(CAM)], []), _round(12, [str(CAM)], [str(CAM)])]
    assert camera_section.camera_offline(rounds, CAM, at(12).replace(minute=10)) is False


def test_camera_still_offline_without_fresh_photo():
    rounds = [_round(7, [str(CAM)], []), _round(9, [str(CAM)], []), _round(12, [str(CAM)], [])]
    assert camera_section.camera_offline(rounds, CAM, at(12).replace(minute=10)) is True


def test_new_camera_single_round_not_offline():
    # 刚登记的相机只有 1 个过了 3 小时的轮次，就算没照片也不算掉线
    rounds = [_round(9, [str(CAM)], []), _round(12, [str(CAM)], [])]
    assert camera_section.camera_offline(rounds, CAM, at(12).replace(minute=10)) is False


def test_dome_adjusted_after_the_missed_rounds_is_online():
    rounds = [_round(7, [str(CAM)], []), _round(8, [str(CAM)], [])]
    now = at(12).replace(minute=10)
    assert camera_section.camera_offline(rounds, CAM, now, at(7).replace(minute=30)) is True
    assert camera_section.camera_offline(rounds, CAM, now, at(9)) is False
