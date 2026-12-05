"""AI 拍照识别接口（真库）：同号重发、塘不可见 404、照片授权、平台超管只读可判、只看 / 只看大屏全 403。

在 people_scene 的 scene（一家新公司：东平 / 西平两个基地各两口塘，真实 HTTP + huahai_farm_runtime）上；
识别配置是假的 KbRecognitionSettings（不读密钥、不起后台进程）；
照片走真实三步上传（Pillow 生成的 64×48 JPEG）。
前提：本地专用测试库已执行 090、091。"""

import hashlib
import io
import json
from pathlib import Path
from uuid import uuid4

from people_scene import command, data, error, new_phone, owner, scene  # noqa: F401
from PIL import Image

from huahai_iot_farm.kb_recognition_provider import KbRecognitionSettings

CREATE, REVIEW = "kb_recognition.create", "kb_recognition.review"


def enable(s):
    s.app.state.farm_service.kb_recognition_settings = KbRecognitionSettings(
        endpoint="https://example.invalid/compatible-mode/v1/chat/completions",
        allowed_origin="https://example.invalid", key_file=Path("/nonexistent"),
        model="qwen3.8-flash", fallback_model="qwen4-35b-a3b", prices={},
    )


def upload(s, client):
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), "green").save(buffer, format="JPEG")
    raw = buffer.getvalue()
    sha = hashlib.sha256(raw).hexdigest()
    ticket = data(client.post(s.path("/media/upload-tickets"), json={
        "client_asset_id": str(uuid4()), "purpose": "KB_RECOGNITION", "content_type": "image/jpeg",
        "byte_size": len(raw), "sha256": sha,
    }), 201)
    put = client.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/jpeg"})
    assert put.status_code == 200, put.text
    data(client.post(s.path(f"/media/{ticket['asset_id']}/complete"), json=command(sha256=sha)))
    return ticket["asset_id"]


def create(s, client, asset, **extra):
    return client.post(s.path("/kb-recognition-jobs"), json={
        "client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": [asset], **extra,
    })


def succeed(job_id):
    """后台进程还没接线：用属主把记录改成识别完成（结果为两个病原候选）。"""
    result = {
        "outcome": "CANDIDATES", "image_kind": "MICROSCOPE", "image_clear": True, "no_match_reason": None,
        "candidates": [{"species_key": "fish", "entry_id": "ich", "name": "小瓜虫", "latin": "",
                        "likelihood": "HIGH", "reason": "圆形虫体", "thumb": "ich-1-thumb.webp"}],
    }
    with owner() as c:
        c.execute(
            "UPDATE farm.kb_recognition_jobs SET state='SUCCEEDED',result=%s::jsonb,image_kind='MICROSCOPE',"
            "finished_at=now() WHERE job_id=%s",
            (json.dumps(result), job_id),
        )


def deny(s, name, *codes):
    """个人调整：收回这些码。"""
    with owner() as c:
        for code in codes:
            c.execute(
                "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
                "allowed,updated_by) VALUES(%s,%s,%s,false,%s)",
                (s.ids.org, s.ids.members[name], code, s.ids.people[name]),
            )


def test_create_replay_returns_same_job_200(scene):  # noqa: F811
    s = scene
    enable(s)
    s.person("养殖员", "FARMER", phone=new_phone(), scopes=[("unit", s.ids.units["east"][0])])
    farmer = s.client("养殖员")
    asset = upload(s, farmer)
    body = {"client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": [asset],
            "unit_id": s.ids.units["east"][0], "note": "鳃上有白点"}
    first = data(farmer.post(s.path("/kb-recognition-jobs"), json=body), 201)
    again = data(farmer.post(s.path("/kb-recognition-jobs"), json=body), 200)
    assert first["job_id"] == again["job_id"] and first["state"] == "QUEUED"
    assert first["images"] == [{"index": 1, "asset_id": asset, "width": 64, "height": 48}]
    listed = data(farmer.get(s.path("/kb-recognition-jobs")))
    assert [item["job_id"] for item in listed["items"]] == [first["job_id"]]
    assert listed["next_cursor"] is None


def test_unit_invisible_is_404_unit_not_found(scene):  # noqa: F811
    s = scene
    enable(s)
    s.person("养殖员", "FARMER", phone=new_phone(), scopes=[("unit", s.ids.units["east"][0])])
    farmer = s.client("养殖员")
    asset = upload(s, farmer)
    with owner() as c:
        foreign = c.execute(
            "SELECT unit_id FROM farm.production_units WHERE organization_id<>%s LIMIT 1", (s.ids.org,)
        ).fetchone()
    for unit in [s.ids.units["east"][1], str(foreign["unit_id"]) if foreign else str(uuid4())]:
        response = create(s, farmer, asset, unit_id=unit)
        assert error(response, 404) == "KB_RECOGNITION_UNIT_NOT_FOUND", unit


def test_reviewer_not_uploader_can_get_access_url_but_neither_permission_cannot(scene):  # noqa: F811
    s = scene
    enable(s)
    pond = s.ids.units["east"][0]
    s.person("养殖员A", "FARMER", phone=new_phone(), scopes=[("unit", pond)])
    s.person("技术员B", "TECHNICIAN", phone=new_phone(), scopes=[("unit", s.ids.units["west"][0])])
    s.person("成员C", "FARMER", phone=new_phone(), scopes=[("unit", pond)])
    s.person("只看", "OBSERVER", phone=new_phone(), scopes=[("unit", pond)])
    s.person("养殖员D", "FARMER", phone=new_phone(), scopes=[("unit", s.ids.units["west"][1])])
    deny(s, "成员C", CREATE, REVIEW)
    farmer = s.client("养殖员A")
    asset = upload(s, farmer)
    data(create(s, farmer, asset, unit_id=pond), 201)
    url = s.path(f"/media/{asset}/access-url")
    assert data(s.client("技术员B").post(url, json={"purpose": "VIEW"}))["url"]
    for name in ("成员C", "只看"):
        assert error(s.client(name).post(url, json={"purpose": "VIEW"}), 403) == "SCOPE_FORBIDDEN", name
    # 有发起权限但看不到这条记录：404，不是 403（小程序遇 403 会锁住公司会话）
    assert error(s.client("养殖员D").post(url, json={"purpose": "VIEW"}), 404) == "RESOURCE_NOT_FOUND"


def test_platform_super_admin_reads_and_reviews_but_cannot_create(scene):  # noqa: F811
    s = scene
    enable(s)
    s.person("养殖员", "FARMER", phone=new_phone(), scopes=[("unit", s.ids.units["east"][0])])
    farmer = s.client("养殖员")
    asset = upload(s, farmer)
    job = data(create(s, farmer, asset), 201)
    succeed(job["job_id"])
    platform = s.client("platform")
    detail = data(platform.get(s.path(f"/kb-recognition-jobs/{job['job_id']}")))
    assert detail["model"] == "qwen3.8-flash" and detail["caps"] == {"retry": False, "review": True}
    assert "model" not in data(farmer.get(s.path(f"/kb-recognition-jobs/{job['job_id']}")))
    reviewed = data(platform.post(s.path(f"/kb-recognition-jobs/{job['job_id']}/reviews"),
                                  json=command(verdict="CORRECT")))
    assert reviewed["review"]["reviewer_origin"] == "PLATFORM"
    assert reviewed["review"]["answer"] == {"type": "ENTRY", "species_key": "fish", "entry_id": "ich",
                                            "name": "小瓜虫"}
    assert error(create(s, platform, asset), 403) == "KB_RECOGNITION_PLATFORM_READONLY"
    ticket = platform.post(s.path("/media/upload-tickets"), json={
        "client_asset_id": str(uuid4()), "purpose": "KB_RECOGNITION", "content_type": "image/jpeg",
        "byte_size": 100, "sha256": "a" * 64,
    })
    assert error(ticket, 403) == "KB_RECOGNITION_PLATFORM_READONLY"


def test_observer_and_screen_viewer_see_nothing(scene):  # noqa: F811
    s = scene
    enable(s)
    pond = s.ids.units["east"][0]
    s.person("养殖员", "FARMER", phone=new_phone(), scopes=[("unit", pond)])
    farmer = s.client("养殖员")
    job = data(create(s, farmer, upload(s, farmer), unit_id=pond), 201)
    s.person("只看", "OBSERVER", phone=new_phone(), scopes=[("unit", pond)])
    s.person("只看大屏", "SCREEN_VIEWER", phone=new_phone(), scopes=[("unit", pond)])
    for name in ("只看", "只看大屏"):
        client = s.client(name)
        paths = ("/kb-recognition/config", "/kb-recognition-jobs", f"/kb-recognition-jobs/{job['job_id']}")
        for path in paths:
            assert error(client.get(s.path(path)), 403) == "SCOPE_FORBIDDEN", (name, path)
