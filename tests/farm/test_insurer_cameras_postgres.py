"""大屏看相机照片 Task 5：保险公司读地块相机照片（视角、历史照片、图片凭据与下载、首页 has_cameras）。

能看 = 地块在一条有效授权里，且（这条授权勾了 CAMERA 或这家保险公司的总开关已开）；看不了一律 404。
真实 HTTP + 本机专用测试库（已执行到 next/148）。相机、视角经公司接口登记，照片用属主连接直接插
（照 test_camera_section_postgres 的造法）；保险场景照 test_insurer_media_postgres。"""

from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from field_scene import make_field
from insurer_scene import _insurer, as_platform, grant, ins, scene  # noqa: F401
from people_scene import PREFIX, command, data, error
from test_camera_registry_postgres import camera, make_box
from test_camera_section_postgres import at, insert
from test_insurer_preview_postgres import _computers
from test_insurers_070_postgres import _cmd

INS = f"{PREFIX}/insurer"
SWITCH = "SELECT admin_rpc.insurer_camera_access_set(%s,%s,%s,%s,%s::jsonb)"
HIDDEN = {"lan_address", "model", "camera_id", "gateway_id", "gateway_code", "box", "box_name",
          "display_name"}


@pytest.fixture
def cam(ins, tmp_path):  # noqa: F811
    b = ins.s
    root = tmp_path / "camera"
    root.mkdir(mode=0o750)
    b.app.state.farm_service.camera_storage_root = root
    uploader = b.ids.people["超管"]

    def setup(name):
        field, box = make_field(ins, name=name), make_box(ins.station)
        cam_id = data(ins.farm.post(b.path(f"/units/{field}/cameras"), json=camera(box)))["camera_id"]
        view = data(ins.farm.post(b.path(f"/units/{field}/camera-views"), json=command(
            camera_id=cam_id, preset_no=None, purpose="PANORAMA", name=name + "全景")))
        return field, box, view

    def photo(field, box, view, captured_at):
        assets = [insert("media_assets", "asset_id", organization_id=b.ids.org, uploaded_by=uploader,
                         client_asset_id=uuid4(), content_type="image/jpeg", byte_size=10,
                         upload_state="VERIFIED", upload_purpose=purpose)
                  for purpose in ("CAMERA_PHOTO", "CAMERA_THUMB")]
        for asset in assets:
            (root / asset).write_bytes(b"\xff\xd8\xff" + asset.encode())
        insert("camera_photos", "photo_id", organization_id=b.ids.org, gateway_id=box,
               camera_id=view["camera_id"], view_id=view["view_id"], unit_id=field, kind="INTRUSION",
               captured_at=captured_at, asset_id=assets[0], thumb_asset_id=assets[1],
               sha256="a" * 64, width=640, height=360)
        return assets[0], (root / assets[0]).read_bytes()

    field, box, view = setup("龙眼园")
    asset, raw = photo(field, box, view, at(9))
    return SimpleNamespace(setup=setup, photo=photo, field=field, box=box, view=view, asset=asset, raw=raw)


def _switch(ins, enabled, version):  # noqa: F811
    return as_platform(ins, SWITCH, (ins.insurer["insurer_id"], enabled, version, "试用开通", _cmd()))


def _views(client, unit):
    return client.get(f"{INS}/units/{unit}/cameras")


def _photos(client, unit, view_id):
    return client.get(f"{INS}/units/{unit}/cameras/{view_id}/photos")


def _access(client, unit, asset):
    return client.post(f"{INS}/units/{unit}/media/{asset}/access")


def test_insurer_reads_views_when_granted_camera(ins, cam):  # noqa: F811
    grant(ins, [cam.field], ["PROFILE", "CAMERA"])
    body = data(_views(ins.client, cam.field))
    (view,) = body["views"]
    assert set(view) == {"view_id", "camera_no", "preset_no", "name", "purpose", "active", "latest"}
    assert not HIDDEN & set(view) and not HIDDEN & set(view["latest"])
    assert "192.168." not in str(body) and "示例型号" not in str(body) and cam.box not in str(body)
    assert view["name"] == "龙眼园全景" and view["latest"]["asset_id"] == cam.asset
    page = data(_photos(ins.client, cam.field, view["view_id"]))
    assert [p["asset_id"] for p in page["items"]] == [cam.asset] and page["next_before"] is None
    assert error(_photos(ins.client, cam.field, uuid4()), 404) == "RESOURCE_NOT_FOUND"


def test_insurer_reads_via_master_switch(ins, cam):  # noqa: F811
    grant(ins, [cam.field], ["PROFILE", "READINGS"])
    assert error(_views(ins.client, cam.field), 404) == "RESOURCE_NOT_FOUND"
    _switch(ins, True, 0)
    assert len(data(_views(ins.client, cam.field))["views"]) == 1
    _switch(ins, False, 1)
    assert error(_views(ins.client, cam.field), 404) == "RESOURCE_NOT_FOUND"
    assert error(_photos(ins.client, cam.field, cam.view["view_id"]), 404) == "RESOURCE_NOT_FOUND"
    assert error(_access(ins.client, cam.field, cam.asset), 404) == "RESOURCE_NOT_FOUND"


def test_expired_grant_404_even_with_switch(ins, cam):  # noqa: F811
    past = date.today() - timedelta(days=30)
    grant(ins, [cam.field], ["PROFILE", "CAMERA"], valid_from=(past - timedelta(days=30)).isoformat(),
          valid_until=past.isoformat())
    _switch(ins, True, 0)
    assert error(_views(ins.client, cam.field), 404) == "RESOURCE_NOT_FOUND"
    assert error(_photos(ins.client, cam.field, cam.view["view_id"]), 404) == "RESOURCE_NOT_FOUND"
    assert error(_access(ins.client, cam.field, cam.asset), 404) == "RESOURCE_NOT_FOUND"
    # 塘口即使授权勾了 CAMERA 也没有相机照片
    grant(ins, [ins.pond_a], ["PROFILE", "CAMERA"])
    assert error(_views(ins.client, ins.pond_a), 404) == "RESOURCE_NOT_FOUND"


def test_camera_image_download_bytes(ins, cam):  # noqa: F811
    other, other_box, other_view = cam.setup("乙地")
    other_asset, _ = cam.photo(other, other_box, other_view, at(10))
    grant(ins, [cam.field], ["PROFILE", "CAMERA"])
    lease = data(_access(ins.client, cam.field, cam.asset))
    got = ins.client.get(lease["url"], headers=lease["headers"])
    assert got.status_code == 200 and got.content == cam.raw
    assert got.headers["content-type"] == "image/jpeg" and got.headers["cache-control"] == "private, no-store"
    # 别的地块（没授权）的照片，拿这块地去换凭据也不行
    assert error(_access(ins.client, cam.field, other_asset), 404) == "RESOURCE_NOT_FOUND"
    assert error(_photos(ins.client, cam.field, other_view["view_id"]), 404) == "RESOURCE_NOT_FOUND"
    # 别家保险公司（没授权）拿不到
    stranger = _insurer(ins.s, ins.admin, ins.admin_session, "别家保险")[3]
    assert error(_access(stranger, cam.field, cam.asset), 404) == "RESOURCE_NOT_FOUND"


def test_platform_preview_reads_cameras(ins, cam, tmp_path):  # noqa: F811
    pc = _computers(ins, tmp_path)["platform"]
    me = f"as_insurer={ins.insurer['insurer_id']}"
    assert error(pc.get(f"{INS}/units/{cam.field}/cameras?{me}"), 404) == "RESOURCE_NOT_FOUND"
    grant(ins, [cam.field], ["PROFILE", "CAMERA"])
    assert len(data(pc.get(f"{INS}/units/{cam.field}/cameras?{me}"))["views"]) == 1
    assert error(pc.get(f"{INS}/units/{cam.field}/cameras"), 404) == "RESOURCE_NOT_FOUND"  # 不带预览参数


def test_home_has_cameras_flag(ins, cam):  # noqa: F811
    bare = make_field(ins, name="没装相机")
    no_cat, _, _ = cam.setup("没开相机")
    grant(ins, [cam.field, bare], ["PROFILE", "CAMERA"])
    grant(ins, [no_cat, ins.pond_a], ["PROFILE"])
    home = data(ins.client.get(f"{INS}/home"))
    flags = {str(u["unit_id"]): u["has_cameras"] for g in home["groups"] for u in g["units"]}
    assert flags == {cam.field: True, bare: False, no_cat: False, ins.pond_a: False}
