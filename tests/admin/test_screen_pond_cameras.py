"""大屏看相机照片 Task 1：公司大屏读地块相机照片的三条只读路由 + 目录 has_cameras。

真实电脑登录（只看大屏的人 / 办公室大屏幕账号）走 /screens/{slug}/ponds/{unit}/cameras…，
连本机任务专用测试库。相机、视角走农事接口登记，照片用属主账号直接插（同 test_camera_section_postgres）。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "farm"))

from field_scene import make_field  # noqa: E402
from people_scene import data, new_phone  # noqa: E402
from people_scene import scene as base_scene  # noqa: E402,F401
from test_camera_section_postgres import at, s  # noqa: E402,F401
from test_screen_accounts_postgres import (  # noqa: E402,F401
    ADMIN,
    admin_app,
    computer,
    create,
    login,
    new_login,
    publish_revision,
    sms_computer,
)


@pytest.fixture
def cam(s, admin_app, monkeypatch):  # noqa: F811
    b = s.s
    b.person("超管", "COMPANY_ADMIN", phone=new_phone(), scope_mode="ALL_COMPANY", owner_of=True)
    publish_revision(b.ids.east, b.ids.west)
    # 大屏和农事接口读同一个照片目录
    monkeypatch.setattr(admin_app.state.farm_service, "camera_storage_root",
                        b.app.state.farm_service.camera_storage_root)
    view = s.view(s.add(1), "北全景")
    old, new = s.photo(view, at(7)), s.photo(view, at(9))
    base = ADMIN + f"/screens/{b.ids.east}/ponds"
    return SimpleNamespace(s=s, b=b, view=view, old=old, new=new, base=base,
                           root=b.app.state.farm_service.camera_storage_root)


def screen_viewer(cam, admin_app):  # noqa: F811
    phone = new_phone()
    cam.b.person("东平看屏人", "SCREEN_VIEWER", phone=phone, scopes=[("station", cam.b.ids.east)])
    return sms_computer(admin_app, phone)


def screen_account(cam, admin_app):  # noqa: F811
    login_name = new_login()
    data(create(cam.b.client("超管"), cam.b, login_name,
                {"mode": "STATIONS", "station_ids": [cam.b.ids.east]}), 201)
    pc = computer(admin_app)
    assert login(pc, login_name) == 200
    return pc


def got(response):
    assert response.status_code == 200, response.text
    return response.json()["data"]


def check_views(cam, pc):
    value = got(pc.get(cam.base + f"/{cam.s.field}/cameras"))
    assert value["unit_id"] == cam.s.field and value["read_only"] is True
    assert {"station", "screen", "revision", "scope_fingerprint"} <= set(value)
    (view,) = value["views"]
    assert (view["view_id"], view["camera_no"], view["name"], view["active"]) == (
        cam.view["view_id"], 1, "北全景", True)
    assert "lan_address" not in view and "model" not in view and "camera_id" not in view
    assert view["latest"]["photo_id"] == cam.new["photo_id"]
    page = got(pc.get(cam.base + f"/{cam.s.field}/cameras/{cam.view['view_id']}/photos"))
    assert [p["photo_id"] for p in page["items"]] == [cam.new["photo_id"], cam.old["photo_id"]]
    assert page["next_before"] is None


def test_screen_viewer_reads_own_station_cameras(cam, admin_app):  # noqa: F811
    with screen_viewer(cam, admin_app) as pc:
        check_views(cam, pc)


def test_screen_device_account_reads_cameras(cam, admin_app):  # noqa: F811
    with screen_account(cam, admin_app) as pc:
        check_views(cam, pc)


@pytest.mark.parametrize("who", [screen_viewer, screen_account], ids=["viewer", "device_account"])
def test_other_station_unit_is_404(cam, admin_app, who):  # noqa: F811
    west = make_field(cam.b, name="西平地块", station=cam.b.ids.west)
    pond = cam.b.ids.units["east"][0]
    with who(cam, admin_app) as pc:
        for unit in (west, pond):
            assert pc.get(cam.base + f"/{unit}/cameras").status_code == 404
            assert pc.get(cam.base + f"/{unit}/cameras/{cam.view['view_id']}/photos").status_code == 404
            assert pc.get(cam.base + f"/{unit}/camera-assets/{cam.new['asset_id']}").status_code == 404
        # 别的基地的大屏本身看不到
        other = ADMIN + f"/screens/{cam.b.ids.west}/ponds/{west}/cameras"
        assert pc.get(other).status_code == 404


def test_asset_bytes_and_other_unit_404(cam, admin_app):  # noqa: F811
    other = make_field(cam.b, name="乙地")
    theirs = cam.s.photo(cam.s.view(cam.s.add(2), "乙地全景", unit=other), at(8), unit=other)
    with screen_account(cam, admin_app) as pc:
        for key in ("asset_id", "thumb_asset_id"):
            response = pc.get(cam.base + f"/{cam.s.field}/camera-assets/{cam.new[key]}")
            assert response.status_code == 200, response.text
            assert response.content == (cam.root / cam.new[key]).read_bytes()
            assert response.headers["content-type"] == "image/jpeg"
            # 路由给 private, no-store；后台统一中间件再收紧成 no-store
            assert "no-store" in response.headers["cache-control"]
        # 照片挂在乙地：用本地块的地址取不到；乙地自己的地址能取
        assert pc.get(cam.base + f"/{cam.s.field}/camera-assets/{theirs['asset_id']}").status_code == 404
        assert pc.get(cam.base + f"/{other}/camera-assets/{cam.new['asset_id']}").status_code == 404
        assert pc.get(cam.base + f"/{other}/camera-assets/{theirs['asset_id']}").status_code == 200


def test_catalog_marks_has_cameras(cam, admin_app):  # noqa: F811
    stopped, empty = make_field(cam.b, name="停用地"), make_field(cam.b, name="空地")
    cam.s.view(cam.s.add(3), "停用视角", active=False, unit=stopped)
    with screen_viewer(cam, admin_app) as pc:
        items = got(pc.get(cam.base))["items"]
    marks = {i["unit_id"]: i["has_cameras"] for i in items}
    assert marks[cam.s.field] is True
    assert marks[stopped] is False and marks[empty] is False
    assert all(marks[pond] is False for pond in cam.b.ids.units["east"])
