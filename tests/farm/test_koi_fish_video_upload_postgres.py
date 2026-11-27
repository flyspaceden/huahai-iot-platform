"""锦鲤“鱼的视频”第 2 步：上传放行 video/mp4，只给锦鲤公司、有“管理鱼档案”的人；视频素材不能挪作他用。

前提：本地专用测试库已执行 next/046；锦鲤用例借 koi_company 夹具把演练公司临时改成锦鲤，结束改回水产养殖。
用例上传的素材行在结束时清掉（ponds 夹具清掉新建的鱼池）。
"""

import hashlib
import io
from uuid import uuid4

import pytest
from koi_fixtures import koi_clients, koi_company, owner  # noqa: F401
from PIL import Image
from test_farm_postgres import ORG_PATH, I, clients, command, database  # noqa: F401
from test_koi_fish_records_postgres import ponds  # noqa: F401

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 500


def jpeg():
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "orange").save(out, format="JPEG")
    return out.getvalue()


@pytest.fixture
def assets():
    made = []
    yield made
    with owner() as c:
        c.execute("DELETE FROM farm.media_assets WHERE asset_id=ANY(%s::uuid[])", (made,))


def ticket(client, data, content_type, purpose="DOCUMENT"):
    return client.post(
        ORG_PATH + "/media/upload-tickets",
        json={
            "client_asset_id": str(uuid4()),
            "content_type": content_type,
            "byte_size": len(data),
            "purpose": purpose,
        },
    )


def put_and_complete(client, assets, data, content_type, sent=None):
    """申请票据 → PUT 文件 → complete；sent 为实际上传的内容（默认与 data 相同）。返回 complete 的响应。"""
    sent = data if sent is None else sent
    t = ticket(client, sent, content_type)
    assert t.status_code == 201, t.text
    asset_id = t.json()["data"]["asset_id"]
    assets.append(asset_id)
    r = client.put(t.json()["data"]["upload_url"], content=sent, headers={"Content-Type": content_type})
    assert r.status_code == 200, r.text
    return asset_id, client.post(
        ORG_PATH + f"/media/{asset_id}/complete",
        json={"client_command_id": str(uuid4()), "sha256": hashlib.sha256(sent).hexdigest()},
    )


def test_koi_member_can_upload_mp4(koi_clients, assets):
    asset_id, r = put_and_complete(koi_clients.farmer, assets, MP4, "video/mp4")
    assert r.status_code == 200, r.text
    assert r.json()["data"]["upload_state"] == "VERIFIED"
    with owner() as c:
        content_type, purpose = c.execute(
            "SELECT content_type,upload_purpose FROM farm.media_assets WHERE asset_id=%s", (asset_id,)
        ).fetchone()
    assert content_type == "video/mp4" and purpose is None
    # 视频不能挂在塘图 / 预警资料 / 检测原件等专用用途上
    r = ticket(koi_clients.farmer, MP4, "video/mp4", purpose="POND_MAP")
    assert r.status_code == 422, r.text


def test_fake_mp4_rejected(koi_clients, assets):
    _, r = put_and_complete(koi_clients.farmer, assets, MP4, "video/mp4", sent=jpeg())
    assert r.status_code == 422, r.text
    assert "文件内容与类型不一致" in r.text


def test_aquaculture_cannot_upload_video(clients, assets):
    """Review Focus 1：水产公司申请视频票据 422；申请 JPEG 票据照旧 201。"""
    farmer = clients["farmer"]
    r = ticket(farmer, MP4, "video/mp4")
    assert r.status_code == 422, r.text
    assert "只有锦鲤公司的鱼档案可以上传视频" in r.text
    r = ticket(farmer, jpeg(), "image/jpeg")
    assert r.status_code == 201, r.text
    assets.append(r.json()["data"]["asset_id"])


def test_video_asset_not_usable_elsewhere(koi_clients, ponds, assets):
    """Review Focus 2：已核验的视频素材不能登记农事照片、不能进文档整理、不能做记录附件。"""
    admin = koi_clients.admin
    asset_id, r = put_and_complete(admin, assets, MP4, "video/mp4")
    assert r.status_code == 200, r.text
    r = admin.post(ORG_PATH + "/photos", json=command(asset_id=asset_id, capture_kind="CAMERA"))
    assert r.status_code == 422, r.text
    r = admin.post(
        ORG_PATH + "/document-jobs",
        json={"client_job_id": str(uuid4()), "name": "视频整理", "asset_ids": [asset_id]},
    )
    assert r.status_code == 422, r.text
    assert "视频只能用在鱼档案里" in r.text
    r = admin.post(
        ORG_PATH + "/production/events",
        json=command(
            event_type="STOCK",
            occurred_at="2026-10-15T08:00:00+08:00",
            unit_id=ponds["one"],
            species_id=I["species_id"],
            count="10",
            cycle_id=str(uuid4()),
            attachments=[asset_id],
        ),
    )
    assert r.status_code == 422, r.text
    assert "视频只能用在鱼档案里" in r.text
