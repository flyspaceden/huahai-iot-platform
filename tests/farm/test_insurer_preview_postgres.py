"""保险查看的电脑会话、平台预览（as_insurer）、按基地取塘轮廓（第 3 期 Task 2）。

- 平台超管带 as_insurer 预览：看到的范围是这家保险公司此刻的授权，不是全公司；
- 别人（养殖公司管理员、保险人员本人、别家保险公司的人）带 as_insurer 一律 404；
- 保险人员的电脑会话与小程序会话读到的相同，电脑账号的基地范围不收窄保险查看；
- /insurer/stations/{id}/geometries：这个基地此刻可见的单元，各取版本号最大的地理范围。
电脑会话用自建的 iam_authenticator（请求头 X-Test-Pc 选身份），做法同 people_scene 的平台超管。
前提：本地专用测试库（已执行 070–075）。"""

import hashlib
import io
import json
from uuid import uuid4

from fastapi.testclient import TestClient
from insurer_scene import ALL, grant, ins, revoke, scene, second_insurer_client  # noqa: F401
from people_scene import RUNTIME_DSN, command, data, error, owner

INS = "/api/iot/farm/v1/insurer"


def _admin_user(person=None):
    """一个后台账号和它的电脑会话；给了 person 就把这个业务人员关联到它。"""
    with owner() as c:
        admin = c.execute(
            "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
            "VALUES(%s,'电脑账号','$argon2id$test','ACTIVE') RETURNING user_id",
            ("p3-pc-" + uuid4().hex,),
        ).fetchone()["user_id"]
        session = c.execute(
            "INSERT INTO iam.admin_sessions(session_family_id,user_id,user_version,token_hash,csrf_hash,"
            "idle_expires_at,absolute_expires_at,auth_time,mfa_assurance) SELECT %s,user_id,version,%s,%s,"
            "now()+interval '1 hour',now()+interval '2 hours',now(),'TOTP' "
            "FROM iam.admin_users WHERE user_id=%s RETURNING session_id",
            (uuid4(), hashlib.sha256(uuid4().bytes).hexdigest(), "f" * 64, admin),
        ).fetchone()["session_id"]
        if person:
            c.execute(
                "UPDATE farm.business_users SET linked_admin_user_id=%s WHERE user_id=%s", (admin, person)
            )
    return str(admin), str(session)


def _computers(ins, tmp_path):  # noqa: F811
    """电脑会话：platform（平台超管）、farm（养殖公司超管，非平台）、insurer（保险人员，基地范围是西平）。"""
    import psycopg

    from huahai_iot_farm import create_farm_app

    farm_admin = _admin_user(ins.s.ids.people["超管"])
    insurer_admin = _admin_user(ins.person)
    principals = {
        "platform": (ins.admin, ins.admin_session, True, None),
        "farm": (*farm_admin, False, None),
        # 电脑账号带了别的基地的范围：保险查看不受它影响
        "insurer": (*insurer_admin, False, [ins.s.ids.west]),
    }

    def iam(request, write):
        found = principals.get(request.headers.get("X-Test-Pc"))
        if not found:
            return None
        admin, session, platform, stations = found
        return {
            "admin_user_id": admin, "admin_session_id": session, "platform_super_admin": platform,
            "organization_ids": None, "station_ids": stations,
        }

    app = create_farm_app(
        lambda: psycopg.connect(RUNTIME_DSN.read_text().strip()),
        private_storage_root=tmp_path, local_test_mode=True, iam_authenticator=iam,
    )
    return {name: TestClient(app, headers={"X-Test-Pc": name}) for name in principals}


def _shape(n):
    return [[120.0 + n, 30.0], [120.1 + n, 30.0], [120.1 + n, 30.1], [120.0 + n, 30.0]]


def _geometry(ins, unit, version, n):  # noqa: F811
    with owner() as c:
        c.execute(
            "INSERT INTO farm.unit_geometry_versions(organization_id,unit_id,version,shape,coordinate_system,"
            "source,valid_from,created_by) VALUES(%s,%s,%s,%s::jsonb,'WGS84','实测',now(),%s)",
            (ins.org, unit, version, json.dumps(_shape(n)), ins.s.ids.people["超管"]),
        )


def _photo(ins, unit_id):  # noqa: F811
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "green").save(buffer, format="PNG")
    raw = buffer.getvalue()
    sha = hashlib.sha256(raw).hexdigest()
    ticket = data(ins.farm.post(ins.s.path("/media/upload-tickets"), json={
        "client_asset_id": str(uuid4()), "purpose": "PHOTO", "content_type": "image/png",
        "byte_size": len(raw), "sha256": sha,
    }), 201)
    put = ins.farm.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/png"})
    assert put.status_code == 200
    data(ins.farm.post(ins.s.path(f"/media/{ticket['asset_id']}/complete"), json=command(sha256=sha)))
    data(ins.farm.post(ins.s.path("/photos"), json=command(
        asset_id=ticket["asset_id"], capture_kind="CAMERA", capture_at="2026-11-20T08:00:00+08:00",
        time_source="DEVICE", latitude=30.1, longitude=120.1, coordinate_system="WGS84", accuracy_m="5",
        note="塘边", unit_id=unit_id,
    )), 201)
    return ticket["asset_id"], raw


def _claims(lease):
    return json.loads(bytes.fromhex(lease["headers"]["X-Farm-Media-Grant"].split(".")[0]))


def test_preview_sees_exactly_the_insurers_grants(ins, tmp_path):  # noqa: F811
    pc = _computers(ins, tmp_path)["platform"]
    asset, raw = _photo(ins, ins.pond_a)
    grant(ins, [ins.pond_a], ["PROFILE", "PHOTOS"])
    me = f"as_insurer={ins.insurer['insurer_id']}"

    # 平台超管自己不是保险人员
    assert error(pc.get(f"{INS}/stations/{ins.station}/geometries"), 404) == "RESOURCE_NOT_FOUND"
    # 预览：只有这家保险公司授权的 pond_a
    items = data(pc.get(f"{INS}/stations/{ins.station}/geometries?{me}"))["items"]
    assert [item["unit_id"] for item in items] == [ins.pond_a]
    assert [p["asset_id"] for p in data(pc.get(f"{INS}/units/{ins.pond_a}/photos?{me}"))["items"]] == [asset]
    # 平台超管自己能看全公司，预览时不能
    assert error(pc.get(f"{INS}/units/{ins.pond_b}/photos?{me}"), 404) == "RESOURCE_NOT_FOUND"
    # 没开“报告和检测资料”
    assert error(pc.get(f"{INS}/units/{ins.pond_a}/documents?{me}"), 404) == "RESOURCE_NOT_FOUND"

    # 文件凭据：记下 as_insurer 和种类，下载按凭据里的 as_insurer 重做判定
    lease = data(pc.post(f"{INS}/units/{ins.pond_a}/media/{asset}/access?{me}"))
    assert lease["url"] == f"{INS}/media/{asset}/download"
    claims = _claims(lease)
    assert claims["kind"] == "INSURER" and claims["as_insurer"] == ins.insurer["insurer_id"]
    got = pc.get(lease["url"], headers=lease["headers"])
    assert got.status_code == 200 and got.content == raw
    # 保险人员本人的凭据不记 as_insurer
    own = data(ins.client.post(f"{INS}/units/{ins.pond_a}/media/{asset}/access"))
    assert _claims(own)["kind"] == "INSURER" and _claims(own)["as_insurer"] is None


def test_preview_is_platform_only(ins, tmp_path):  # noqa: F811
    pcs = _computers(ins, tmp_path)
    grant(ins, [ins.pond_a], ["PROFILE", "PHOTOS"])
    me = f"as_insurer={ins.insurer['insurer_id']}"
    others = [ins.farm, pcs["farm"], ins.client, pcs["insurer"], second_insurer_client(ins)]
    for client in others:
        for path in (f"/stations/{ins.station}/geometries", f"/units/{ins.pond_a}/photos"):
            assert error(client.get(f"{INS}{path}?{me}"), 404) == "RESOURCE_NOT_FOUND", path
    # 编号不存在、不是合法编号：平台超管也 404
    for bad in (str(uuid4()), "not-a-uuid", ""):
        response = pcs["platform"].get(f"{INS}/stations/{ins.station}/geometries?as_insurer={bad}")
        assert error(response, 404) == "RESOURCE_NOT_FOUND", bad


def test_cookie_session_of_insurer_person_reads_like_miniapp(ins, tmp_path):  # noqa: F811
    pc = _computers(ins, tmp_path)["insurer"]
    _photo(ins, ins.pond_a)
    _geometry(ins, ins.pond_a, 1, 0)
    grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE", "PHOTOS"])
    for path in (f"/stations/{ins.station}/geometries", f"/units/{ins.pond_a}/photos"):
        assert data(pc.get(INS + path)) == data(ins.client.get(INS + path)), path


def test_iam_station_limit_does_not_narrow_insurer_view(ins, tmp_path):  # noqa: F811
    pc = _computers(ins, tmp_path)["insurer"]  # 电脑账号的基地范围是西平，塘在东平
    grant(ins, [ins.pond_a], ["PROFILE"])
    assert data(pc.get(f"{INS}/units/{ins.pond_a}"))["unit_id"] == ins.pond_a


def test_station_geometries(ins):  # noqa: F811
    _geometry(ins, ins.pond_a, 1, 0)
    _geometry(ins, ins.pond_a, 2, 5)
    grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE"])
    items = data(ins.client.get(f"{INS}/stations/{ins.station}/geometries"))["items"]
    by_unit = {item["unit_id"]: item for item in items}
    assert set(by_unit) == {ins.pond_a, ins.pond_b}
    assert set(items[0]) == {"unit_id", "name", "unit_type", "geometry"}
    assert by_unit[ins.pond_a]["geometry"] == {"shape": _shape(5), "coordinate_system": "WGS84"}
    assert by_unit[ins.pond_b]["geometry"] is None
    assert by_unit[ins.pond_a]["unit_type"] == "POND" and by_unit[ins.pond_a]["name"]
    # 这个基地没有任何可见单元
    assert error(ins.client.get(f"{INS}/stations/{ins.s.ids.west}/geometries"), 404) == "RESOURCE_NOT_FOUND"


def test_platform_preview_reads_every_screen_category(ins, tmp_path):  # noqa: F811
    """合并后核对（第 3 期 Task 6）：平台超管的电脑会话带 as_insurer，逐个读 me、units、home、alerts、
    readings、ai、records、weather、documents 都能按预览读到；只开档案时，其余各类 404。"""
    pc = _computers(ins, tmp_path)["platform"]
    me = f"as_insurer={ins.insurer['insurer_id']}"
    unit = f"/units/{ins.pond_a}"
    paths = ("/home", "/alerts?state=open", unit + "/readings", unit + "/ai", unit + "/records",
             unit + "/weather", unit + "/documents")

    live = grant(ins, [ins.pond_a], ALL)
    joiner = lambda path: INS + path + ("&" if "?" in path else "?") + me  # noqa: E731
    got = data(pc.get(joiner("/me")))
    assert got["insurer"] == {"insurer_id": ins.insurer["insurer_id"], "name": ins.insurer["name"]}
    groups = data(pc.get(joiner("/units")))["groups"]
    assert [u["unit_id"] for g in groups for u in g["units"]] == [ins.pond_a]
    home = data(pc.get(joiner("/home")))
    assert [u["unit_id"] for g in home["groups"] for u in g["units"]] == [ins.pond_a]
    for path in paths:
        assert pc.get(joiner(path)).status_code == 200, path
    revoke(ins, live)

    only = grant(ins, [ins.pond_a], ["PROFILE"])
    for path in paths[2:]:
        assert error(pc.get(joiner(path)), 404) == "RESOURCE_NOT_FOUND", path
    revoke(ins, only)


def test_view_by_company_refuses_preview_for_non_platform():
    """as_insurer 有值但调用人不是平台超管：直接 404，不静默返回空列表（不碰库）。"""
    import pytest

    from huahai_iot_farm import insurer_access
    from huahai_iot_farm.repository import FarmError

    actor = {"user_id": str(uuid4()), "admin_user_id": str(uuid4()), "platform_super_admin": False}
    with pytest.raises(FarmError) as raised:
        insurer_access.view_by_company(
            object(), actor, "PROFILE", lambda tx, units: units, as_insurer=str(uuid4())
        )
    assert raised.value.status == 404


def test_preview_actor_drops_permission_admin_flags():
    """预览事务身份不带操作人自己的权限管理身份。"""
    from huahai_iot_farm import insurer_access

    actor = {
        "user_id": str(uuid4()), "admin_user_id": str(uuid4()), "platform_super_admin": True,
        "iam_stations": [str(uuid4())], "platform_permission_admin": True, "owner_permission_admin": True,
        "trusted_company_permission_owner": True,
    }
    preview = insurer_access._preview_actor(actor)
    assert preview["user_id"] is None and preview["iam_stations"] is None
    assert preview["platform_permission_admin"] is False
    assert preview["owner_permission_admin"] is False
    assert preview["trusted_company_permission_owner"] is False
