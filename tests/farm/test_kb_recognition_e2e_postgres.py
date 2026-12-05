"""AI 拍照识别 Task 10：本地端到端验证（假模型、不读密钥、不联网）。

在 people_scene 的 scene 上（一家新公司 + 真实 HTTP + huahai_farm_runtime；私有目录 = tmp_path）：
照片走真实三步上传，后台识别进程直接调 kb_recognition_worker.run_once，模型用 worker 用例里的假 provider。
认领是跨公司的：每个用例前后由 owner 把库里残留的未结束识别任务收成终态（同 worker 用例）。
前提：本地专用测试库已执行 090、091、092。"""

import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from people_scene import command, data, new_phone, owner, scene  # noqa: F401
from PIL import Image
from test_kb_recognition_worker_postgres import (
    FALLBACK,
    FALLBACK_MESSAGE,
    PRIMARY,
    FakeProvider,
    _settle_leftovers,
    row,
    settings,
    usage,
)

from huahai_iot_farm import kb_recognition_export
from huahai_iot_farm import kb_recognition_knowledge as kb
from huahai_iot_farm import kb_recognition_worker as worker
from huahai_iot_farm.kb_recognition_provider import KbProviderError


class RaisingProvider:
    """每次都在“已开始”之后抛异常的假模型。"""

    def __init__(self, error=None):
        self.error, self.calls = error or RuntimeError("假模型故障"), []

    def recognize(self, *, model, prompt, images, on_attempt_started):
        on_attempt_started()
        self.calls.append(model)
        raise self.error


@pytest.fixture
def s(scene):  # noqa: F811
    _settle_leftovers()
    scene.service = scene.app.state.farm_service
    scene.service.kb_recognition_settings = settings()
    pond = scene.ids.units["east"][0]
    scene.pond = pond
    scene.person("养殖员", "FARMER", phone=new_phone(), scopes=[("unit", pond)])
    scene.farmer = scene.client("养殖员")
    yield scene
    _settle_leftovers()


def upload(s, client, color, purpose="KB_RECOGNITION", **extra):
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buffer, format="JPEG")
    raw = buffer.getvalue()
    sha = hashlib.sha256(raw).hexdigest()
    ticket = data(client.post(s.path("/media/upload-tickets"), json={
        "client_asset_id": str(uuid4()), "purpose": purpose, "content_type": "image/jpeg",
        "byte_size": len(raw), "sha256": sha, **extra,
    }), 201)
    put = client.put(ticket["upload_url"], content=raw, headers={"Content-Type": "image/jpeg"})
    assert put.status_code == 200, put.text
    data(client.post(s.path(f"/media/{ticket['asset_id']}/complete"), json=command(sha256=sha)))
    return ticket["asset_id"]


def create(s, assets):
    return data(s.farmer.post(s.path("/kb-recognition-jobs"), json={
        "client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": assets, "unit_id": s.pond,
    }), 201)


def get(s, job, client=None):
    return data((client or s.farmer).get(s.path(f"/kb-recognition-jobs/{job}")))


def retry(s, job):
    return data(s.farmer.post(s.path(f"/kb-recognition-jobs/{job}/retry"),
                              json={"client_job_id": str(uuid4())}), 201)["job_id"]


def test_end_to_end_miniapp_flow(s, tmp_path):
    fake = FakeProvider(**{PRIMARY: "ok"})
    s.service.kb_recognition_provider = fake
    assets = [upload(s, s.farmer, "green"), upload(s, s.farmer, "red")]
    job = create(s, assets)
    assert job["state"] == "QUEUED" and [i["asset_id"] for i in job["images"]] == assets
    job_id = job["job_id"]

    assert worker.run_once(s.service) is True
    detail = get(s, job_id)
    assert detail["state"] == "SUCCEEDED"
    candidates = detail["result"]["candidates"]
    assert 1 <= len(candidates) <= 3
    known = {entry.entry_id for entry in kb.snapshot("fish").entries}
    assert all(c["entry_id"] in known and c["detail_available"] is True for c in candidates)

    s.person("技术员", "TECHNICIAN", phone=new_phone(), scopes=[("unit", s.pond)])
    technician = s.client("技术员")
    listed = data(technician.get(s.path("/kb-recognition-jobs"), params={"scope": "all"}))
    assert job_id in [item["job_id"] for item in listed["items"]]
    wrong = data(technician.post(s.path(f"/kb-recognition-jobs/{job_id}/reviews"), json=command(
        verdict="WRONG", answer={"type": "NOT_IN_LIBRARY", "name": "不明寄生虫"})))
    assert wrong["review"]["verdict"] == "WRONG"

    platform = s.client("platform")
    data(platform.post(s.path(f"/kb-recognition-jobs/{job_id}/reviews"), json=command(verdict="CORRECT")))
    assert get(s, job_id, platform)["review"]["reviewer_origin"] == "PLATFORM"

    [record] = usage(job_id)
    assert record["outcome"] == "SUCCEEDED" and record["cost_yuan"] > 0
    assert fake.calls == [PRIMARY]

    today = datetime.now(timezone(timedelta(hours=8))).date()
    out = tmp_path / "export"
    assert kb_recognition_export.export(s.service, s.ids.org, today, today, out) == 1
    [line] = [json.loads(x) for x in (out / "labels.jsonl").read_text(encoding="utf-8").splitlines()]
    assert line["label"]["reviewer_origin"] == "PLATFORM"


def test_end_to_end_unknown_then_retry(s):
    s.service.kb_recognition_settings = settings(fallback=None)
    first = create(s, [upload(s, s.farmer, "green")])["job_id"]
    assert row(first)["fallback_model"] is None
    timeout = RaisingProvider(KbProviderError("KB_RECOGNITION_PROVIDER_TIMEOUT", True, "UNKNOWN"))
    s.service.kb_recognition_provider = timeout
    assert worker.run_once(s.service) is True
    assert get(s, first)["state"] == "UNKNOWN" and timeout.calls == [PRIMARY]

    again = retry(s, first)
    fake = FakeProvider(**{PRIMARY: "ok"})
    s.service.kb_recognition_provider = fake
    assert worker.run_once(s.service) is True
    assert worker.run_once(s.service) is False
    assert get(s, again)["state"] == "SUCCEEDED" and fake.calls == [PRIMARY]
    # 原任务从未被再次调用：仍是 UNKNOWN、只调过 1 次、只有 1 条用量
    assert row(first)["state"] == "UNKNOWN" and row(first)["attempts"] == 1
    assert [u["outcome"] for u in usage(first)] == ["UNKNOWN"]
    assert [u["outcome"] for u in usage(again)] == ["SUCCEEDED"]


def test_end_to_end_automatic_fallback(s):
    job = create(s, [upload(s, s.farmer, "green")])["job_id"]
    fake = FakeProvider(**{PRIMARY: "timeout", FALLBACK: "ok"})
    s.service.kb_recognition_provider = fake
    assert worker.run_once(s.service) is True
    waiting = get(s, job)
    assert (waiting["state"], waiting["message"]) == ("QUEUED", FALLBACK_MESSAGE)
    assert worker.run_once(s.service) is True
    assert get(s, job)["state"] == "SUCCEEDED"
    assert get(s, job, s.client("platform"))["model"] == FALLBACK
    assert [(u["attempt_no"], u["model"], u["outcome"]) for u in usage(job)] == [
        (1, PRIMARY, "UNKNOWN"), (2, FALLBACK, "SUCCEEDED")]
    assert fake.calls == [PRIMARY, FALLBACK]

    again = retry(s, job)
    fake = FakeProvider(**{PRIMARY: "ok", FALLBACK: "ok"})
    s.service.kb_recognition_provider = fake
    assert worker.run_once(s.service) is True
    assert fake.calls == [PRIMARY] and get(s, again)["state"] == "SUCCEEDED"


def test_other_features_unaffected_when_provider_raises(s):
    s.person("场长", "MANAGER", phone=new_phone(), scope_mode="ALL_COMPANY")
    manager = s.client("场长")
    raising = RaisingProvider()
    s.service.kb_recognition_provider = raising
    job = create(s, [upload(s, s.farmer, "green")])["job_id"]
    # 主模型抛异常 → 换后备 → 后备也抛异常 → 结果未知
    assert [worker.run_once(s.service) for _ in range(3)] == [True, True, False]
    assert get(s, job)["state"] == "UNKNOWN" and raising.calls == [PRIMARY, FALLBACK]

    assert upload(s, manager, "blue", purpose="PHOTO")
    data(manager.get(s.path("/pond-maps")))
    species = data(manager.get(s.path("/knowledge/species")))["items"]
    key = next(item["key"] for item in species if item["source"] == "SPECIES")
    data(manager.get(s.path(f"/knowledge/species/{key}")))
    assert manager.get(s.path("/knowledge/pathogen-media/ich-1-thumb.webp")).status_code == 200
