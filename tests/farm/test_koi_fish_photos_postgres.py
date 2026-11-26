"""锦鲤通道第 2 步（我的鱼）：鱼照片登记、小图、作废、补体长、按鱼池范围授权下载。

前提：本地专用测试库已执行 next/044；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
小图文件写在每条用例自己的临时私有目录（tmp_path）；用例上传的素材行、新建的成员 / 鱼池 / 分组在结束时清掉。
"""

import hashlib
import io
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from koi_fixtures import koi_clients, koi_company, koi_unit, owner, set_business_type  # noqa: F401
from PIL import Image
from test_farm_postgres import ORG_PATH, I, clients, database  # noqa: F401
from test_koi_fish_postgres import FISH, listing, login, reason, wipe
from test_koi_fish_records_postgres import detail, fish_in, insert_pond, ponds, post, staff, today  # noqa: F401

from huahai_iot_farm.koi_fish_photos import thumb_asset_id_for
from huahai_iot_farm.local_fixture import LOCAL_PROFILES

PHOTOS = ORG_PATH + "/koi/fish-photos"
NOW = "2026-11-26T10:00:00+08:00"


@pytest.fixture
def env(ponds):
    """在 ponds 之上记下本条用例上传的素材（含推出的小图编号），结束时先清鱼档案再删素材行。"""
    assets = []
    ponds["assets"] = assets
    yield ponds
    wipe()
    with owner() as c:
        c.execute("DELETE FROM farm.media_assets WHERE asset_id=ANY(%s::uuid[])", (assets,))


def jpeg(width=1200, height=1800):
    out = io.BytesIO()
    Image.new("RGB", (width, height), "orange").save(out, format="JPEG")
    return out.getvalue()


BROKEN = b"\xff\xd8\xff\xe0" + b"not really a jpeg" * 50


def upload(client, env, data, content_type="image/jpeg"):
    """走现有上传三步，purpose 用小程序实际会发的 DOCUMENT（库里 upload_purpose 为空）。"""
    ticket = client.post(
        ORG_PATH + "/media/upload-tickets",
        json={
            "client_asset_id": str(uuid4()),
            "content_type": content_type,
            "byte_size": len(data),
            "purpose": "DOCUMENT",
        },
    )
    assert ticket.status_code == 201, ticket.text
    asset_id = ticket.json()["data"]["asset_id"]
    env["assets"] += [asset_id, str(thumb_asset_id_for(asset_id))]
    r = client.put(ticket.json()["data"]["upload_url"], content=data, headers={"Content-Type": content_type})
    assert r.status_code == 200, r.text
    r = client.post(
        ORG_PATH + f"/media/{asset_id}/complete",
        json={"client_command_id": str(uuid4()), "sha256": hashlib.sha256(data).hexdigest()},
    )
    assert r.status_code == 200, r.text
    return asset_id


def register(client, fish_id, attachments, expect=201, **body):
    payload = {
        "client_command_id": str(uuid4()),
        "attachments": attachments,
        "taken_at": NOW,
        "time_source": "DEVICE",
        "length_cm": None,
        **body,
    }
    response = client.post(f"{FISH}/{fish_id}/photos", json=payload)
    if expect is not None:
        assert response.status_code == expect, response.text
    return response


def access(client, asset_id):
    return client.post(ORG_PATH + f"/media/{asset_id}/access-url", json={}).status_code


def member(database, tmp_path, env, *, organization_id=None, role="FARMER", scoped=False):
    """新建成员（默认 FARMER 全公司）；scoped=True 时只负责一个新建的分组（里面一口新鱼池），返回 (客户端, user_id, 别组池)。"""
    user_id, far = str(uuid4()), None
    env["extra"]["users"].append(user_id)
    with owner() as c:
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'锦鲤照片测试成员')", (user_id,))
        membership = c.execute(
            """INSERT INTO farm.company_memberships(organization_id,user_id,role_code,scope_mode)
 VALUES(%s,%s,%s,%s) RETURNING membership_id""",
            (organization_id or I["organization_id"], user_id, role, "SCOPED" if scoped else "ALL_COMPANY"),
        ).fetchone()[0]
        if scoped:
            group_id = str(uuid4())
            c.execute(
                "INSERT INTO farm.management_groups(group_id,organization_id,station_id,name) VALUES(%s,%s,%s,%s)",
                (group_id, I["organization_id"], I["station_id"], "锦鲤照片分组-" + group_id[:6]),
            )
            env["extra"]["groups"].append(group_id)
            far = insert_pond(c, "别组池-" + env["suffix"], group_id)
            env["extra"]["units"].append(far)
            c.execute(
                "INSERT INTO farm.member_scopes(organization_id,membership_id,group_id,granted_by) VALUES(%s,%s,%s,%s)",
                (I["organization_id"], membership, group_id, LOCAL_PROFILES["admin"]),
            )
    client = login(database, tmp_path, organization_id or I["organization_id"], user_id)
    return client, user_id, membership, far


def test_register_makes_thumbnail_and_shows_in_detail(tmp_path, koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    asset = upload(admin, env, jpeg())
    data = register(admin, fish_id, [asset], length_cm=48).json()["data"]
    thumb = data["thumb_asset_id"]
    assert thumb == str(thumb_asset_id_for(asset)) and data["asset_id"] == asset and data["fish_id"] == fish_id
    [photo] = detail(admin, fish_id)["photos"]
    assert photo["photo_id"] == data["photo_id"] and photo["thumb_asset_id"] == thumb
    assert photo["length_cm"] == 48.0 and photo["can_void"] is True
    assert photo["unit_name"] == "1号锦鲤池-" + env["suffix"]
    [row] = listing(admin)["items"]
    assert row["photo_count"] == 1 and row["latest_length_cm"] == 48.0
    assert row["cover"]["thumb_asset_id"] == thumb and row["cover"]["asset_id"] == asset
    path = tmp_path / thumb
    assert path.is_file() and path.stat().st_mode & 0o777 == 0o600
    with Image.open(path) as image:
        assert image.format == "JPEG" and max(image.size) <= 640
    with owner() as c:
        uploaded_by, client_asset_id, state, key, purpose = c.execute(
            """SELECT uploaded_by,client_asset_id,upload_state,object_key,upload_purpose
 FROM farm.media_assets WHERE asset_id=%s""",
            (thumb,),
        ).fetchone()
    assert str(uploaded_by) == LOCAL_PROFILES["admin"] and str(client_asset_id) == thumb
    assert state == "VERIFIED" and key == thumb and purpose is None
    assert access(admin, thumb) == 200


def test_register_replay_does_not_duplicate(koi_clients, env):
    """Review Focus 1：补传到一半超时再重试，同一命令编号只登记一次；回执能从 sync/receipts 取回。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    asset = upload(admin, env, jpeg(300, 200))
    body = {
        "client_command_id": str(uuid4()),
        "attachments": [asset],
        "taken_at": NOW,
        "time_source": "USER_REPORTED",
        "length_cm": None,
    }
    first = admin.post(f"{FISH}/{fish_id}/photos", json=body)
    assert first.status_code == 201, first.text
    again = admin.post(f"{FISH}/{fish_id}/photos", json=body)
    assert again.status_code in {200, 201}, again.text
    assert again.json()["data"]["photo_id"] == first.json()["data"]["photo_id"]
    assert again.json()["data"]["replayed"] is True
    with owner() as c:
        photos = c.execute("SELECT count(*) FROM farm.koi_fish_photos WHERE fish_id=%s", (fish_id,)).fetchone()[0]
        thumbs = c.execute(
            "SELECT count(*) FROM farm.media_assets WHERE asset_id=%s", (str(thumb_asset_id_for(asset)),)
        ).fetchone()[0]
    assert photos == 1 and thumbs == 1
    receipt = admin.get(ORG_PATH + f"/sync/receipts/{body['client_command_id']}")
    assert receipt.status_code == 200, receipt.text
    got = receipt.json()["data"]
    assert got["photo_id"] == first.json()["data"]["photo_id"] and got["asset_id"] == asset


def test_broken_image_registers_without_thumbnail(koi_clients, env):
    """Review Focus 4：文件头是 JPEG 但内容损坏——登记照样成功，没有小图，列表退回用原图。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    asset = upload(admin, env, BROKEN)
    data = register(admin, fish_id, [asset]).json()["data"]
    assert data["thumb_asset_id"] is None
    [row] = listing(admin)["items"]
    assert row["cover"] == {
        "photo_id": data["photo_id"],
        "asset_id": asset,
        "thumb_asset_id": None,
        "taken_at": row["cover"]["taken_at"],
    }


def test_other_member_can_download_within_scope(database, tmp_path, koi_clients, env):
    """Review Focus 2：员工传的照片，场长能取原图和小图；只负责别的鱼池的员工、另一家公司的人取不到。"""
    admin = koi_clients.admin
    farmer, *_ = member(database, tmp_path, env)
    fish_id = fish_in(admin, env)
    asset = upload(farmer, env, jpeg(800, 600))
    thumb = register(farmer, fish_id, [asset]).json()["data"]["thumb_asset_id"]
    assert thumb
    assert access(admin, asset) == 200 and access(admin, thumb) == 200
    scoped, *_ = member(database, tmp_path, env, scoped=True)
    assert access(scoped, asset) in {403, 404} and access(scoped, thumb) in {403, 404}
    outsider, *_ = member(database, tmp_path, env, organization_id=I["other_organization_id"])
    for asset_id in (asset, thumb):
        r = outsider.post(
            f"/api/iot/farm/v1/organizations/{I['other_organization_id']}/media/{asset_id}/access-url", json={}
        )
        assert r.status_code == 404, r.text


def test_deleted_fish_photos_not_downloadable(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    asset = upload(admin, env, jpeg(400, 400))
    thumb = register(admin, fish_id, [asset]).json()["data"]["thumb_asset_id"]
    post(admin, f"{FISH}/{fish_id}/deletion", confirm_code="K-012")
    assert access(admin, asset) == 404 and access(admin, thumb) == 404
    register(admin, fish_id, [upload(admin, env, jpeg(100, 100))], 404)


def test_void_hides_photo_and_blocks_download(database, tmp_path, koi_clients, env):
    admin = koi_clients.admin
    farmer, *_ = member(database, tmp_path, env)
    other, *_ = member(database, tmp_path, env)
    fish_id = fish_in(admin, env)
    older = register(farmer, fish_id, [upload(farmer, env, jpeg(200, 200))], taken_at="2026-11-20T09:00:00+08:00")
    newer_asset = upload(farmer, env, jpeg(200, 300))
    newer = register(farmer, fish_id, [newer_asset]).json()["data"]
    assert listing(admin)["items"][0]["cover"]["photo_id"] == newer["photo_id"]
    # 别人录的：没有“撤销照片”的员工看到 can_void=False、作废 403
    assert [p["can_void"] for p in detail(other, fish_id)["photos"]] == [False, False]
    post(other, f"{PHOTOS}/{newer['photo_id']}/voids", 403)
    # 本人作废：详情里没有它、封面换成上一张；同一命令重放结果相同；再要下载地址 404
    body = {"command_id": str(uuid4())}
    first = farmer.post(f"{PHOTOS}/{newer['photo_id']}/voids", json=body)
    assert first.status_code == 200 and first.json()["data"]["voided"] is True
    assert farmer.post(f"{PHOTOS}/{newer['photo_id']}/voids", json=body).json()["data"]["replayed"] is True
    [left] = detail(admin, fish_id)["photos"]
    assert left["photo_id"] == older.json()["data"]["photo_id"]
    [row] = listing(admin)["items"]
    assert row["photo_count"] == 1 and row["cover"]["photo_id"] == left["photo_id"]
    assert access(farmer, newer_asset) == 404 and access(admin, newer["thumb_asset_id"]) == 404
    # 场长（有撤销照片）能作废员工录的：照片数归零、没有封面
    post(admin, f"{PHOTOS}/{left['photo_id']}/voids")
    [row] = listing(admin)["items"]
    assert row["photo_count"] == 0 and row["cover"] is None
    post(admin, f"{PHOTOS}/{uuid4()}/voids", 404)


def test_set_length(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo_id = register(admin, fish_id, [upload(admin, env, jpeg(200, 200))]).json()["data"]["photo_id"]
    url = f"{PHOTOS}/{photo_id}/length"
    assert post(admin, url, length_cm=52.5).json()["data"]["length_cm"] == 52.5
    assert detail(admin, fish_id)["photos"][0]["length_cm"] == 52.5
    assert listing(admin)["items"][0]["latest_length_cm"] == 52.5
    for bad in (0, 151, 48.25):
        post(admin, url, 422, length_cm=bad)
    assert post(admin, url, length_cm=None).json()["data"]["length_cm"] is None
    post(admin, f"{PHOTOS}/{photo_id}/voids")
    post(admin, url, 404, length_cm=50)


def test_register_rules(database, tmp_path, koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    a, b = upload(admin, env, jpeg(100, 100)), upload(admin, env, jpeg(120, 100))
    register(admin, fish_id, [a, b], 422)
    register(admin, fish_id, [], 422)
    farmer, *_ = member(database, tmp_path, env)
    theirs = upload(farmer, env, jpeg(100, 120))
    assert register(admin, fish_id, [theirs], None).status_code in {403, 404}
    pdf = upload(admin, env, b"%PDF-1.4\n%fake\n", "application/pdf")
    register(admin, fish_id, [pdf], 422)
    register(admin, fish_id, [a], 201, length_cm=48)
    second = fish_in(admin, env, code="K-013")
    response = register(admin, second, [a], 409)
    assert reason(response) == "KOI_PHOTO_ASSET_USED"
    register(admin, fish_id, [b], 422, taken_at=(datetime.now(UTC) + timedelta(days=1)).isoformat())
    register(admin, fish_id, [b], 422, length_cm=48.25)
    post(admin, f"{FISH}/{second}/status", status="SOLD", status_date=str(today() - timedelta(days=1)))
    response = register(admin, second, [b], 409, taken_at=datetime.now(UTC).isoformat())
    assert reason(response) == "KOI_FISH_NOT_KEEPING"


def test_photo_taken_before_leaving_registers_after_sold(koi_clients, env):
    """R11：没网时拍的照片，补传前鱼被改成已出售——拍摄时间（按基地时区）在离场那天及以前的照常登记；
    之后的 409 “拍照时这条鱼已经不在养了”。离场日期 D，基地时区 Asia/Shanghai（UTC+8）。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    left = today() - timedelta(days=3)
    post(admin, f"{FISH}/{fish_id}/status", status="SOLD", status_date=str(left))
    before = f"{left - timedelta(days=1)}T10:00:00+08:00"
    day_before = register(admin, fish_id, [upload(admin, env, jpeg(200, 200))], taken_at=before)
    # D 15:59Z = 基地 D 23:59：离场当天，放行
    same_day = register(admin, fish_id, [upload(admin, env, jpeg(200, 210))], taken_at=f"{left}T15:59:00Z")
    photos = detail(admin, fish_id)["photos"]
    assert [p["photo_id"] for p in photos] == [
        day_before.json()["data"]["photo_id"],
        same_day.json()["data"]["photo_id"],
    ]
    # D 16:30Z 按 UTC 还是 D，按基地时区已是 D+1 00:30：拒绝
    after = (f"{left}T16:30:00Z", f"{left + timedelta(days=1)}T08:00:00+08:00", datetime.now(UTC).isoformat())
    for taken_at in after:
        response = register(admin, fish_id, [upload(admin, env, jpeg(200, 220))], 409, taken_at=taken_at)
        assert reason(response) == "KOI_FISH_NOT_KEEPING"
        assert "拍照时这条鱼已经不在养了" in response.text
    assert len(detail(admin, fish_id)["photos"]) == 2


def test_deleted_sold_fish_still_404(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    left = today() - timedelta(days=3)
    post(admin, f"{FISH}/{fish_id}/status", status="SOLD", status_date=str(left))
    post(admin, f"{FISH}/{fish_id}/deletion", confirm_code="K-012")
    register(admin, fish_id, [upload(admin, env, jpeg(200, 200))], 404, taken_at=f"{left}T09:00:00+08:00")


def test_replay_after_fish_sold_returns_original_receipt(koi_clients, env):
    """离线重放：登记成功后鱼被改成已出售（离场日早于拍摄时间），同一命令编号再发仍拿回原回执。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    body = {
        "client_command_id": str(uuid4()),
        "attachments": [upload(admin, env, jpeg(200, 200))],
        "taken_at": datetime.now(UTC).isoformat(),
        "time_source": "DEVICE",
        "length_cm": None,
    }
    first = admin.post(f"{FISH}/{fish_id}/photos", json=body)
    assert first.status_code == 201, first.text
    post(admin, f"{FISH}/{fish_id}/status", status="SOLD", status_date=str(today() - timedelta(days=1)))
    again = admin.post(f"{FISH}/{fish_id}/photos", json=body)
    assert again.status_code in {200, 201}, again.text
    assert again.json()["data"]["photo_id"] == first.json()["data"]["photo_id"]
    assert again.json()["data"]["replayed"] is True


def _override(membership, code, allowed):
    with owner() as c:
        c.execute(
            """INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,allowed,updated_by)
 VALUES(%s,%s,%s,%s,%s) ON CONFLICT(membership_id,permission_code) DO UPDATE SET allowed=EXCLUDED.allowed""",
            (I["organization_id"], membership, code, allowed, LOCAL_PROFILES["admin"]),
        )


def _drop_overrides(membership):
    with owner() as c:
        c.execute("DELETE FROM farm.member_permission_overrides WHERE membership_id=%s", (membership,))


def _ticket(client):
    return client.post(
        ORG_PATH + "/media/upload-tickets",
        json={"client_asset_id": str(uuid4()), "content_type": "image/jpeg", "byte_size": 10, "purpose": "DOCUMENT"},
    )


def test_upload_gate_allows_koi_fish_manage(database, tmp_path, koi_clients, env):
    """只看成员（没有拍照上传等任何上传权限）个人调整加上“管理鱼档案”后，能申请上传票据。"""
    viewer, user_id, membership, _ = member(database, tmp_path, env, role="OBSERVER")
    try:
        assert _ticket(viewer).status_code == 403
        _override(membership, "koi.fish.manage", True)
        response = _ticket(viewer)
        assert response.status_code == 201, response.text
        env["assets"].append(response.json()["data"]["asset_id"])
    finally:
        _drop_overrides(membership)


def test_can_delete_needs_manage_and_void(database, tmp_path, koi_clients, env):  # noqa: F811
    """详情里的 can_delete 要同时有“管理鱼档案”和“撤销照片”（删除接口本身也要两者）：
    只有 photos.void 没有 manage 时为 False。"""
    fish_id = fish_in(koi_clients.admin, env)
    viewer, user_id, membership, _ = member(database, tmp_path, env, role="OBSERVER")
    try:
        _override(membership, "photos.void", True)
        data = viewer.get(f"{FISH}/{fish_id}").json()["data"]
        assert data["can_manage"] is False and data["can_delete"] is False
        _override(membership, "koi.fish.manage", True)
        data = viewer.get(f"{FISH}/{fish_id}").json()["data"]
        assert data["can_manage"] is True and data["can_delete"] is True
        _override(membership, "photos.void", False)
        assert viewer.get(f"{FISH}/{fish_id}").json()["data"]["can_delete"] is False
    finally:
        _drop_overrides(membership)


def test_aquaculture_photo_library_unchanged(database, tmp_path, koi_clients, env):
    """水产不变：水产公司的照片库里不出现鱼照片；只有“管理鱼档案”个人调整的成员仍不能申请上传票据。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    asset = upload(admin, env, jpeg(200, 200))
    thumb = register(admin, fish_id, [asset]).json()["data"]["thumb_asset_id"]
    viewer, user_id, membership, _ = member(database, tmp_path, env, role="OBSERVER")
    _override(membership, "koi.fish.manage", True)
    set_business_type("AQUACULTURE")
    try:
        photos = admin.get(ORG_PATH + "/photos")
        assert photos.status_code == 200, photos.text
        assert asset not in photos.text and thumb not in photos.text
        assert _ticket(viewer).status_code == 403
    finally:
        set_business_type("KOI")
        _drop_overrides(membership)


def png(width, height):
    out = io.BytesIO()
    Image.new("RGB", (width, height), "orange").save(out, format="PNG")
    return out.getvalue()


def test_large_jpeg_gets_thumbnail(tmp_path, koi_clients, env):
    """4800 万像素手机照片（8000×6000 JPEG）：缩小比例解码后照常生成小图（R6）。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    data = register(admin, fish_id, [upload(admin, env, jpeg(8000, 6000))]).json()["data"]
    assert data["thumb_asset_id"]
    with Image.open(tmp_path / data["thumb_asset_id"]) as image:
        assert max(image.size) <= 640


def test_oversized_png_registers_without_thumbnail(tmp_path, koi_clients, env):
    """PNG 不能缩小解码：超过 4000 万像素不生成小图，登记照常成功。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    asset = upload(admin, env, png(8000, 5001), "image/png")
    data = register(admin, fish_id, [asset]).json()["data"]
    assert data["thumb_asset_id"] is None
    assert not (tmp_path / str(thumb_asset_id_for(asset))).exists()


def test_asset_used_elsewhere_is_rejected(koi_clients, env):
    """已被别的功能用过的素材（这里是计数任务的输入）不能再登记成鱼照片。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    asset = upload(admin, env, jpeg(200, 200))
    job_id = str(uuid4())
    with owner() as c:
        c.execute(
            """INSERT INTO farm.counting_jobs(job_id,organization_id,created_by,client_job_id,input_asset_id,state)
 VALUES(%s,%s,%s,%s,%s,'FAILED')""",
            (job_id, I["organization_id"], LOCAL_PROFILES["admin"], str(uuid4()), asset),
        )
    try:
        response = register(admin, fish_id, [asset], 409)
        assert reason(response) == "KOI_PHOTO_ASSET_USED"
    finally:
        with owner() as c:
            c.execute("DELETE FROM farm.counting_jobs WHERE job_id=%s", (job_id,))


def test_uploader_loses_download_after_fish_moves_out_of_scope(database, tmp_path, koi_clients, env):
    """上传者本人：鱼被换到他不负责的鱼池后，原图和小图都取不到。"""
    admin = koi_clients.admin
    scoped, _, _, far = member(database, tmp_path, env, scoped=True)
    fish_id = fish_in(admin, {**env, "one": far})
    asset = upload(scoped, env, jpeg(300, 300))
    thumb = register(scoped, fish_id, [asset]).json()["data"]["thumb_asset_id"]
    assert access(scoped, asset) == 200
    post(admin, f"{FISH}/{fish_id}/moves", unit_id=env["one"], moved_on=str(today()))
    assert access(scoped, asset) in {403, 404} and access(scoped, thumb) in {403, 404}
