"""大屏看相机照片 Task 1：照片只读投影 camera_reads（真实库，运行账号事务）。
camera_reads 不查权限、不查成员（调用方负责范围），这里直接拿场长的只读事务调。"""

from datetime import datetime
from uuid import uuid4

import pytest
from field_scene import make_field
from people_scene import owner
from people_scene import scene as base_scene  # noqa: F401
from test_camera_section_postgres import at, s  # noqa: F401

from huahai_iot_farm import camera_reads
from huahai_iot_farm.repository import FarmError


def read(s, operation):  # noqa: F811
    b = s.s
    return b.app.state.farm_service.repository.run(
        b.ids.people["东平场长"], b.ids.org, operation, read_only=True,
    )


def test_views_lists_latest_photo_per_view(s):  # noqa: F811
    one, ptz = s.add(1), s.add(2, "PTZ")
    north, third = s.view(one, "北全景"), s.view(ptz, "三号位", 3)
    s.photo(north, at(7))
    newest = s.photo(north, at(9))
    s.photo(third, at(8))
    latest_third = s.photo(third, at(10))
    s.view(ptz, "停用无照片", 5, active=False)  # 停用又没有照片：不列

    views = read(s, lambda tx: camera_reads.views(tx, s.field))
    assert [(v["camera_no"], v["preset_no"], v["name"]) for v in views] == [
        (1, None, "北全景"), (2, 3, "三号位")]
    for view in views:
        assert set(view) == {"view_id", "camera_no", "preset_no", "name", "purpose", "active", "latest"}
        assert set(view["latest"]) == {"photo_id", "captured_at", "thumb_asset_id", "asset_id"}
    first, second = views
    assert str(first["view_id"]) == north["view_id"] and first["active"] is True
    assert {k: str(first["latest"][k]) for k in ("photo_id", "asset_id", "thumb_asset_id")} == newest
    assert datetime.fromisoformat(first["latest"]["captured_at"]) == at(9)
    assert str(second["latest"]["photo_id"]) == latest_third["photo_id"]


def test_photos_pages_twelve_and_cursor(s):  # noqa: F811
    view = s.view(s.add(1), "北全景")
    made = {s.photo(view, at(hour))["photo_id"] for hour in range(13)}

    first = read(s, lambda tx: camera_reads.photos(tx, s.field, view["view_id"], before=None))
    assert len(first["items"]) == 12 and first["next_before"]
    assert set(first["items"][0]) == {"photo_id", "captured_at", "kind", "asset_id", "thumb_asset_id"}
    assert datetime.fromisoformat(first["items"][0]["captured_at"]) == at(12)
    cursor = first["next_before"]
    second = read(s, lambda tx: camera_reads.photos(tx, s.field, view["view_id"], before=cursor))
    assert len(second["items"]) == 1 and second["next_before"] is None
    assert {str(p["photo_id"]) for p in first["items"] + second["items"]} == made


def test_view_moved_to_other_unit_not_listed_here(s):  # noqa: F811
    ptz = s.add(1, "PTZ")
    old = s.view(ptz, "三号位", 3)
    s.photo(old, at(7))
    other = make_field(s.s, name="乙地")
    moved = s.view(ptz, "三号位", 3, unit=other)

    assert read(s, lambda tx: camera_reads.views(tx, s.field)) == []
    (there,) = read(s, lambda tx: camera_reads.views(tx, other))
    assert str(there["view_id"]) == moved["view_id"] and there["latest"] is None
    for view_id in (old["view_id"], moved["view_id"], str(uuid4())):
        with pytest.raises(FarmError) as denied:
            read(s, lambda tx, v=view_id: camera_reads.photos(tx, s.field, v, before=None))
        assert (denied.value.status, denied.value.code) == (404, "RESOURCE_NOT_FOUND")


def test_asset_in_unit_rejects_other_unit(s):  # noqa: F811
    cam = s.add(1)
    other = make_field(s.s, name="乙地")
    mine = s.photo(s.view(cam, "北全景"), at(7))
    theirs = s.photo(s.view(s.add(2), "乙地全景", unit=other), at(7), unit=other)

    for key in ("asset_id", "thumb_asset_id"):
        got = read(s, lambda tx, k=key: camera_reads.asset_in_unit(tx, s.field, mine[k]))
        assert got == {"asset_id": got["asset_id"], "content_type": "image/jpeg", "byte_size": 10}
        assert str(got["asset_id"]) == mine[key]
        assert read(s, lambda tx, k=key: camera_reads.asset_in_unit(tx, s.field, theirs[k])) is None
    assert read(s, lambda tx: camera_reads.asset_in_unit(tx, s.field, uuid4())) is None


def test_has_cameras_only_active(s):  # noqa: F811
    stopped, empty = make_field(s.s, name="停用地"), make_field(s.s, name="空地")
    s.view(s.add(1), "北全景")
    s.view(s.add(2), "停用视角", active=False, unit=stopped)

    got = read(s, lambda tx: camera_reads.has_cameras(tx, [s.field, stopped, empty]))
    assert got == {s.field}
    assert read(s, lambda tx: camera_reads.has_cameras(tx, [])) == set()


def test_removed_camera_disappears(s):  # noqa: F811
    """删掉一台相机：大屏和保险公司看不到它的视角和旧照片，另一台照旧；照片还在库里。"""
    one, two = s.add(1), s.add(2)
    shot, blank = s.view(one, "北全景"), s.view(two, "南全景")
    s.photo(shot, at(7))
    with owner() as c:
        c.execute("UPDATE farm.cameras SET status='REMOVED',removed_at=now() WHERE camera_id=ANY(%s::uuid[])",
                  ([one],))

    assert read(s, lambda tx: camera_reads.has_cameras(tx, [s.field])) == {s.field}
    (view,) = read(s, lambda tx: camera_reads.views(tx, s.field))
    assert str(view["view_id"]) == blank["view_id"] and view["active"] is True
    with pytest.raises(FarmError):
        read(s, lambda tx: camera_reads.photos(tx, s.field, shot["view_id"], before=None))
    with owner() as c:
        assert c.execute("SELECT count(*) AS n FROM farm.camera_photos WHERE camera_id=%s", (one,)).fetchone()["n"] == 1
        c.execute("UPDATE farm.cameras SET status='REMOVED',removed_at=now() WHERE camera_id=%s", (two,))
    assert read(s, lambda tx: camera_reads.has_cameras(tx, [s.field])) == set()
    assert read(s, lambda tx: camera_reads.views(tx, s.field)) == []
