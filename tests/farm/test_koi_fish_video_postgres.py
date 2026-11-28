"""锦鲤“鱼的视频”第 3 步：登记短视频、每条鱼最多 10 段、列表与详情、下载授权。

前提：本地专用测试库已执行 next/046；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
视频登记 attachments 正好 2 个：第 1 个是 mp4、第 2 个是 JPEG / PNG 封面；小图由封面生成。
用例上传的素材行（含封面推出的小图编号）、新建的成员 / 鱼池在结束时清掉。
"""

import io
from uuid import uuid4

from koi_fixtures import koi_clients, koi_company, owner  # noqa: F401
from PIL import Image
from test_farm_postgres import I, clients, database  # noqa: F401
from test_koi_fish_photos_postgres import PHOTOS, access, env, jpeg, member, register, upload  # noqa: F401
from test_koi_fish_postgres import FISH, listing, reason
from test_koi_fish_records_postgres import detail, fish_in, ponds, post  # noqa: F401

from huahai_iot_farm.koi_fish_photos import thumb_asset_id_for
from huahai_iot_farm.models import KoiFishPhotoIn
from huahai_iot_farm.repository import digest

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 500


def mp4():
    """每段视频内容不同（sha 不同），避免同内容素材互相影响。"""
    return MP4 + uuid4().bytes


def cover(seed=0):
    out = io.BytesIO()
    Image.new("RGB", (320 + seed, 240), "orange").save(out, format="JPEG")
    return out.getvalue()


def video(client, env, seed=0):
    """上传一段视频 + 一张封面，返回 (视频素材, 封面素材)。"""
    return upload(client, env, mp4(), "video/mp4"), upload(client, env, cover(seed))


def register_video(client, fish_id, attachments, expect=201, **body):
    return register(client, fish_id, attachments, expect, media_kind="VIDEO", duration_s=18, **body)


def test_register_video_and_show_in_detail(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    vid, cov = video(admin, env)
    data = register_video(admin, fish_id, [vid, cov]).json()["data"]
    assert data["asset_id"] == vid and data["thumb_asset_id"] == str(thumb_asset_id_for(cov))
    got = detail(admin, fish_id)
    [item] = got["photos"]
    assert item["media_kind"] == "VIDEO" and item["duration_s"] == 18.0
    assert item["asset_id"] == vid and item["cover_asset_id"] == cov
    assert item["thumb_asset_id"] == str(thumb_asset_id_for(cov)) and item["length_cm"] is None
    assert got["video_count"] == 1 and got["fish"]["photo_count"] == 0
    [row] = listing(admin)["items"]
    assert row["photo_count"] == 0 and row["video_count"] == 1 and row["cover"] is None
    assert row["latest_length_cm"] is None
    # 视频不能补体长
    response = post(admin, f"{PHOTOS}/{data['photo_id']}/length", 422, length_cm=50)
    assert "视频不能填体长" in response.text


def test_video_limit_and_replay(koi_clients, env):
    """Review Focus 3：第 10 段重放拿回原回执、不占名额；第 11 段 409；作废一段后第 11 段成功。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    receipts = []
    for i in range(9):
        receipts.append(register_video(admin, fish_id, list(video(admin, env, i))).json()["data"])
    tenth = {
        "client_command_id": str(uuid4()),
        "attachments": list(video(admin, env, 9)),
        "taken_at": "2026-11-26T10:00:00+08:00",
        "time_source": "DEVICE",
        "media_kind": "VIDEO",
        "duration_s": 29.5,
    }
    first = admin.post(f"{FISH}/{fish_id}/photos", json=tenth)
    assert first.status_code == 201, first.text
    eleventh = list(video(admin, env, 10))
    response = register_video(admin, fish_id, eleventh, 409)
    assert reason(response) == "KOI_FISH_VIDEO_LIMIT"
    assert "这条鱼已经有 10 段视频了，请先作废旧的再拍" in response.text
    again = admin.post(f"{FISH}/{fish_id}/photos", json=tenth)
    assert again.status_code in {200, 201}, again.text
    assert again.json()["data"]["photo_id"] == first.json()["data"]["photo_id"]
    assert again.json()["data"]["replayed"] is True
    assert detail(admin, fish_id)["video_count"] == 10
    post(admin, f"{PHOTOS}/{receipts[0]['photo_id']}/voids")
    register_video(admin, fish_id, eleventh)
    assert detail(admin, fish_id)["video_count"] == 10


def test_video_requires_two_attachments(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    vid, cov = video(admin, env)
    register_video(admin, fish_id, [vid], 422)
    register_video(admin, fish_id, [cov, vid], 422)
    register_video(admin, fish_id, [vid, cov], 422, length_cm=48)
    register(admin, fish_id, [vid, cov], 422, media_kind="VIDEO", duration_s=31.5)
    register(admin, fish_id, [vid, cov], 422, media_kind="VIDEO")
    # 照片不带时长；mp4 不能当照片登记
    register(admin, fish_id, [cov], 422, duration_s=10)
    register(admin, fish_id, [vid], 422)
    register_video(admin, fish_id, [vid, cov])
    # 用过的视频 / 封面不能再登记
    other_vid, other_cov = video(admin, env, 1)
    assert reason(register_video(admin, fish_id, [other_vid, cov], 409)) == "KOI_PHOTO_ASSET_USED"
    assert reason(register_video(admin, fish_id, [vid, other_cov], 409)) == "KOI_PHOTO_ASSET_USED"
    assert reason(register(admin, fish_id, [cov], 409)) == "KOI_PHOTO_ASSET_USED"


def test_video_download_scope(database, tmp_path, koi_clients, env):
    """本公司场长能取视频、封面、封面小图；别的鱼池的员工、另一家公司取不到；作废后三个都 404。"""
    admin = koi_clients.admin
    farmer, *_ = member(database, tmp_path, env)
    fish_id = fish_in(admin, env)
    vid, cov = video(farmer, env)
    data = register_video(farmer, fish_id, [vid, cov]).json()["data"]
    thumb = data["thumb_asset_id"]
    assets = (vid, cov, thumb)
    assert [access(admin, a) for a in assets] == [200, 200, 200]
    scoped, *_ = member(database, tmp_path, env, scoped=True)
    assert all(access(scoped, a) in {403, 404} for a in assets)
    outsider, *_ = member(database, tmp_path, env, organization_id=I["other_organization_id"])
    for asset_id in assets:
        r = outsider.post(
            f"/api/iot/farm/v1/organizations/{I['other_organization_id']}/media/{asset_id}/access-url",
            json={},
        )
        assert r.status_code == 404, r.text
    post(admin, f"{PHOTOS}/{data['photo_id']}/voids")
    assert [access(admin, a) for a in assets] == [404, 404, 404]


def test_photo_behaviour_unchanged(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    asset = upload(admin, env, jpeg(400, 300))
    data = register(admin, fish_id, [asset], length_cm=48).json()["data"]
    assert set(data) == {"photo_id", "fish_id", "asset_id", "thumb_asset_id", "receipt_id", "replayed"}
    [item] = detail(admin, fish_id)["photos"]
    assert item["media_kind"] == "PHOTO" and item["duration_s"] is None and item["cover_asset_id"] is None
    [row] = listing(admin)["items"]
    assert row["photo_count"] == 1 and row["video_count"] == 0 and row["latest_length_cm"] == 48.0
    assert row["cover"]["asset_id"] == asset


def _receipt_hash(command_id, new_hash=None):
    """读（可选改写）一条命令回执的 payload_hash；回执只增不改，改写时临时跳过触发器。"""
    with owner() as c:
        if new_hash is not None:
            with c.transaction():
                c.execute("SET LOCAL session_replication_role=replica")
                c.execute(
                    "UPDATE farm.command_receipts SET payload_hash=%s WHERE client_command_id=%s",
                    (new_hash, command_id),
                )
        return c.execute(
            "SELECT payload_hash FROM farm.command_receipts WHERE client_command_id=%s", (command_id,)
        ).fetchone()[0]


def test_photo_command_from_before_deploy_still_replays(koi_clients, env):
    """上线前发出的照片命令（请求里没有 media_kind / duration_s，回执按旧形状算 hash），
    上线后补发仍拿回原回执；
    新的视频命令 hash 带这两个字段。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    body = {
        "client_command_id": str(uuid4()),
        "attachments": [upload(admin, env, jpeg(200, 200))],
        "taken_at": "2026-11-26T10:00:00+08:00",
        "time_source": "DEVICE",
        "length_cm": None,
    }
    first = admin.post(f"{FISH}/{fish_id}/photos", json=body)
    assert first.status_code == 201, first.text
    route = f"koi-fish-photo:{fish_id}"
    old_payload = KoiFishPhotoIn(**body).model_dump(mode="json")
    old_payload.pop("media_kind")
    old_payload.pop("duration_s")
    old_hash = digest({"route": route, "payload": old_payload})
    assert _receipt_hash(body["client_command_id"]) == old_hash  # 不带新字段时就是旧形状
    _receipt_hash(body["client_command_id"], old_hash)
    again = admin.post(f"{FISH}/{fish_id}/photos", json=body)
    assert again.status_code in {200, 201}, again.text
    assert again.json()["data"]["replayed"] is True
    assert again.json()["data"]["photo_id"] == first.json()["data"]["photo_id"]
    # 视频命令：hash 含 media_kind 和 duration_s
    vid, cov = video(admin, env)
    video_body = {
        **body,
        "client_command_id": str(uuid4()),
        "attachments": [vid, cov],
        "media_kind": "VIDEO",
        "duration_s": 18,
    }
    assert admin.post(f"{FISH}/{fish_id}/photos", json=video_body).status_code == 201
    full = KoiFishPhotoIn(**video_body).model_dump(mode="json")
    assert full["media_kind"] == "VIDEO" and full["duration_s"] is not None
    assert _receipt_hash(video_body["client_command_id"]) == digest({"route": route, "payload": full})
