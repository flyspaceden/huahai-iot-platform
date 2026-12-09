"""AI 拍照识别接口（无库）：权限矩阵、开关、平台只读、查看口径、Job 字段、模型参数、判断答案、
nginx、上传票据。

假 service：context 直接给身份；run 把假 tx 交给业务函数，假 tx 记下调用的 SQL 并返回预设行。"""

import io
import re
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from huahai_iot_farm import kb_recognition_service as svc
from huahai_iot_farm import models as m
from huahai_iot_farm.api import install_farm_routes
from huahai_iot_farm.kb_recognition_provider import KbRecognitionSettings
from huahai_iot_farm.repository import FarmError

ROOT = Path(__file__).resolve().parents[2]
ORG = str(uuid4())
BASE = f"/api/iot/farm/v1/organizations/{ORG}"
ME = str(uuid4())
OTHER = str(uuid4())
CREATE, REVIEW = "kb_recognition.create", "kb_recognition.review"
EVERYTHING = {CREATE, REVIEW, "photos.read", "members.update"}


def settings(fallback="qwen4-35b-a3b"):
    return KbRecognitionSettings(
        endpoint="https://example.invalid/compatible-mode/v1/chat/completions",
        allowed_origin="https://example.invalid", key_file=Path("/nonexistent"),
        model="qwen3.8-flash", fallback_model=fallback, prices={},
    )


def job_row(state="SUCCEEDED", attempt_no=1, *, outcome="CANDIDATES", candidates=None, created_by=ME,
            review=None):
    result = None
    if state == "SUCCEEDED":
        result = {
            "outcome": outcome, "image_kind": "MICROSCOPE", "image_clear": True,
            "candidates": candidates if candidates is not None else (
                [
                    {"species_key": "fish", "entry_id": "ich", "name": "小瓜虫", "latin": "Ichthyophthirius",
                     "likelihood": "HIGH", "reason": "圆形虫体", "thumb": "ich-1-thumb.webp"},
                    {"species_key": "fish", "entry_id": "trichodina", "name": "车轮虫", "latin": "Trichodina",
                     "likelihood": "LOW", "reason": "可见齿环", "thumb": "trichodina-1-thumb.webp"},
                ] if outcome == "CANDIDATES" else []
            ),
            "no_match_reason": None if outcome == "CANDIDATES" else "库里没有",
        }
    return {
        "job_id": str(uuid4()), "organization_id": ORG, "species_key": "fish", "unit_id": None,
        "unit_name": None, "note": "", "origin": "MINIAPP", "state": state, "error_code": None,
        "model": "qwen4-35b-a3b" if attempt_no == 2 else "qwen3.8-flash", "attempt_no": attempt_no,
        "prompt_version": "kb-recognition-v1", "knowledge_version": "pathogen:x", "result": result,
        "image_kind": "MICROSCOPE" if result else None,
        "created_at": "2026-12-05T08:00:00.123456Z",
        "finished_at": "2026-12-05T08:00:07.654321Z" if result else None,
        "created_by": created_by, "creator_name": "张三", "retry_of": None,
        "images": [{"index": 1, "asset_id": str(uuid4()), "width": 64, "height": 48}],
        "review": review,
    }


class FakeTx:
    def __init__(self, perms, *, platform=False, job=None, jobs=(), koi=False):
        self.actor, self.org = ME, ORG
        self.koi = koi
        self.platform_super_admin = platform
        self.insurer_units = None
        self.perms = set(perms)
        self.job = job
        self.jobs = list(jobs)
        self.sql = []

    def membership(self):
        return {"role_code": "FARMER", "scope_mode": "SCOPED"}

    def permissions(self):
        return set(self.perms)

    def require(self, code):
        if code not in self.perms:
            raise FarmError("SCOPE_FORBIDDEN", "没有权限", 403)

    def resource(self, kind, resource_id, lock=False):
        return {"unit_id": resource_id}

    def one(self, sql, params=()):
        self.sql.append((sql, params))
        if "kb_recognition_create" in sql or "kb_recognition_retry" in sql:
            return {"v": {"job_id": self.job["job_id"], "replayed": False}}
        if "kb_recognition_get" in sql:
            return {"v": self.job}
        if "kb_recognition_list" in sql:
            return {"v": self.jobs}
        if "kb_recognition_add_review" in sql:
            return {"v": {"review_id": str(uuid4()), "replayed": False}}
        if "media_assets" in sql:
            return {"n": len(params[1])}
        if "company_business_type" in sql:
            return {"business_type": "KOI" if self.koi else "AQUACULTURE"}
        raise AssertionError("不应调用的 SQL: " + sql)

    def called(self, name):
        return [params for sql, params in self.sql if name in sql]


def make_client(tx, *, kb_settings=None, root=None):
    service = SimpleNamespace(
        context=lambda request, organization_id=None, write=False: {"user_id": ME},
        run=lambda actor, org, operation: operation(tx),
        kb_recognition_settings=kb_settings,
        private_storage_root=root or Path("/nonexistent"),
    )
    return TestClient(install_farm_routes(FastAPI(), service=service))


def jpeg(root, asset_id):
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), "green").save(buffer, format="JPEG")
    (root / str(asset_id)).write_bytes(buffer.getvalue())


def reason(response, status):
    assert response.status_code == status, response.text
    return response.json()["error"]["reason_code"]


def test_config_caps_matrix():
    for perms, platform, expected in (
        ({CREATE}, False, {"create": True, "review": False}),
        ({REVIEW}, False, {"create": False, "review": True}),
        (EVERYTHING, True, {"create": False, "review": True}),
    ):
        body = make_client(FakeTx(perms, platform=platform), kb_settings=settings()).get(
            BASE + "/kb-recognition/config"
        )
        assert body.status_code == 200, body.text
        data = body.json()["data"]
        assert data["caps"] == expected
        assert data["disclaimer"] == "AI 识别结果仅供参考，请结合现场检查确认"
        assert data["max_images"] == 3 and data["enabled"] is True
        assert [item["key"] for item in data["species"]][:2] == ["fish", "tilapia"]
    denied = make_client(FakeTx({"photos.read"}), kb_settings=settings()).get(BASE + "/kb-recognition/config")
    assert reason(denied, 403) == "SCOPE_FORBIDDEN"


def test_create_disabled_is_503():
    response = make_client(FakeTx({CREATE}, job=job_row())).post(BASE + "/kb-recognition-jobs", json={
        "client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": [str(uuid4())],
    })
    assert reason(response, 503) == "KB_RECOGNITION_DISABLED"
    assert response.json()["error"]["retryable"] is True


def test_platform_cannot_create_or_retry():
    tx = FakeTx(EVERYTHING, platform=True, job=job_row())
    client = make_client(tx, kb_settings=settings())
    created = client.post(BASE + "/kb-recognition-jobs", json={
        "client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": [str(uuid4())],
    })
    retried = client.post(
        BASE + f"/kb-recognition-jobs/{uuid4()}/retry", json={"client_job_id": str(uuid4())}
    )
    assert reason(created, 403) == reason(retried, 403) == "KB_RECOGNITION_PLATFORM_READONLY"
    assert tx.sql == []


def test_scope_all_requires_review():
    tx = FakeTx({CREATE}, jobs=[job_row()])
    client = make_client(tx, kb_settings=settings())
    assert reason(client.get(BASE + "/kb-recognition-jobs?scope=all"), 403) == "SCOPE_FORBIDDEN"
    listed = client.get(BASE + "/kb-recognition-jobs")
    assert listed.status_code == 200, listed.text
    assert tx.called("kb_recognition_list")[-1][0] == "MINE"


def test_job_view_fields_and_platform_model():
    def view(row, kind="COMPANY", include_reasons=False):
        return svc.job_view(row, actor=ME, view=kind, perms=frozenset({CREATE, REVIEW}), enabled=True,
                            include_reasons=include_reasons)

    gone = {"species_key": "fish", "entry_id": "no-such-entry", "name": "旧条目", "latin": "",
            "likelihood": "MEDIUM", "reason": "", "thumb": "old-1-thumb.webp"}
    row = job_row(candidates=[job_row()["result"]["candidates"][0], gone])
    company = view(row)
    assert company["state_label"] == "已完成" and company["message"] == "" and company["error_code"] is None
    assert company["created_at"] == "2026-12-05T08:00:00Z"
    assert company["finished_at"] == "2026-12-05T08:00:07Z"
    first, second = company["result"]["candidates"]
    assert first["likelihood_label"] == "可能性较高" and first["detail_available"] is True
    assert first["thumb"] == "ich-1-thumb.webp"
    assert second["detail_available"] is False and second["thumb"] is None
    assert "reason" not in first
    assert "reason" in view(row, include_reasons=True)["result"]["candidates"][0]
    assert "model" not in company
    assert view(row, "PLATFORM")["model"] == "qwen3.8-flash"
    assert company["created_by"] == {"name": "张三", "is_me": True}
    assert company["caps"] == {"retry": True, "review": True}

    fallback = view(job_row("QUEUED", 2))
    assert fallback["message"] == "第一次识别没有成功，正在换用备用模型再识别一次"
    assert fallback["result"] is None and fallback["caps"]["review"] is False
    assert view(job_row("QUEUED", 1))["message"] == ""
    for output in (company, fallback, view(row, "PLATFORM"), view(row, "MINE")):
        assert not {"attempt_no", "primary_model", "fallback_model"} & set(output)


def test_create_and_retry_pass_configured_models(tmp_path):
    asset = uuid4()
    jpeg(tmp_path, asset)
    for fallback, expected in (("qwen4-35b-a3b", "qwen4-35b-a3b"), (None, "")):
        tx = FakeTx({CREATE}, job=job_row("QUEUED"))
        client = make_client(tx, kb_settings=settings(fallback), root=tmp_path)
        created = client.post(BASE + "/kb-recognition-jobs", json={
            "client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": [str(asset)],
        })
        assert created.status_code == 201, created.text
        params = tx.called("kb_recognition_create")[0]
        assert params[4:6] == ("qwen3.8-flash", expected)
        assert params[6].obj == [{"asset_id": str(asset), "width": 64, "height": 48}]
        retried = client.post(
            BASE + f"/kb-recognition-jobs/{uuid4()}/retry", json={"client_job_id": str(uuid4())}
        )
        assert retried.status_code == 201, retried.text
        retry = tx.called("kb_recognition_retry")[0]
        assert retry[3:5] == ("qwen3.8-flash", expected)
        assert retry[5] != params[7]  # 重新识别的请求摘要与新建不同（含原记录编号）


def review_answer(job, body):
    tx = FakeTx({REVIEW}, job=job)
    response = make_client(tx, kb_settings=settings()).post(
        BASE + f"/kb-recognition-jobs/{job['job_id']}/reviews",
        json={"client_command_id": str(uuid4()), **body},
    )
    if response.status_code != 200:
        return response
    return tx.called("kb_recognition_add_review")[0][4].obj


def test_review_answer_rules():
    job = job_row()
    assert review_answer(job, {"verdict": "CORRECT"}) == {
        "type": "ENTRY", "species_key": "fish", "entry_id": "ich", "name": "小瓜虫"}
    outsider = review_answer(job, {"verdict": "CORRECT", "answer": {
        "type": "ENTRY", "species_key": "fish", "entry_id": "dactylogyrus"}})
    assert reason(outsider, 422) == "KB_RECOGNITION_ANSWER_INVALID"
    assert reason(review_answer(job, {"verdict": "WRONG"}), 422) == "KB_RECOGNITION_ANSWER_INVALID"
    too_long = review_answer(
        job, {"verdict": "WRONG", "answer": {"type": "NOT_IN_LIBRARY", "name": "名" * 61}}
    )
    assert reason(too_long, 422) == "KB_RECOGNITION_ANSWER_INVALID"
    assert review_answer(job_row(outcome="NO_MATCH"), {"verdict": "CORRECT"}) == {
        "type": "NOT_IN_LIBRARY", "name": None}


KOI_CANDIDATES = [{"species_key": "koi", "entry_id": "khv", "name": "锦鲤疱疹病毒病", "latin": "CyHV-3",
                   "likelihood": "HIGH", "reason": "鳃坏死", "thumb": "koi-khv-1-thumb.webp"}]


def koi_row():
    return {**job_row(candidates=KOI_CANDIDATES), "species_key": "koi"}


def test_config_species_by_company_type():
    keys = lambda koi: [s["key"] for s in make_client(FakeTx({CREATE}, koi=koi), kb_settings=settings())
                        .get(BASE + "/kb-recognition/config").json()["data"]["species"]]
    # 12-07：锦鲤公司只剩锦鲤；其他公司原 6 个品种不变
    assert keys(True) == ["koi"]
    assert keys(False) == ["fish", "tilapia", "lychee", "longan", "cherry_tomato", "agarwood"]


def test_koi_create_only_for_koi_company(tmp_path):
    asset = uuid4(); jpeg(tmp_path, asset)
    body = {"client_job_id": str(uuid4()), "species_key": "koi", "asset_ids": [str(asset)]}
    tx = FakeTx({CREATE}, job=koi_row())
    assert reason(make_client(tx, kb_settings=settings(), root=tmp_path).post(BASE + "/kb-recognition-jobs", json=body), 422) \
        == "KB_RECOGNITION_SPECIES_INVALID"
    assert tx.called("kb_recognition_create") == []
    tx = FakeTx({CREATE}, job=koi_row(), koi=True)
    created = make_client(tx, kb_settings=settings(), root=tmp_path).post(BASE + "/kb-recognition-jobs", json=body)
    assert created.status_code == 201 and tx.called("kb_recognition_create")[0][1] == "koi"
    # 锦鲤公司发其他品种 → 与未知品种同一错误码
    tx = FakeTx({CREATE}, job=job_row(), koi=True)
    fish = {**body, "client_job_id": str(uuid4()), "species_key": "fish"}
    assert reason(make_client(tx, kb_settings=settings(), root=tmp_path).post(BASE + "/kb-recognition-jobs", json=fish),
                  422) == "KB_RECOGNITION_SPECIES_INVALID"
    assert tx.called("kb_recognition_create") == []


def test_koi_company_old_fish_job_cannot_retry():
    view = svc.job_view(job_row(), actor=ME, view="COMPANY", perms=frozenset({CREATE, REVIEW}), enabled=True,
                        include_reasons=True, koi=True)
    assert view["species_name"] == "鱼类通用"
    assert view["caps"]["retry"] is False and view["caps"]["review"] is True
    for job, koi in ((job_row(), True), (koi_row(), False)):
        tx = FakeTx({CREATE}, job=job, koi=koi)
        retried = make_client(tx, kb_settings=settings()).post(
            BASE + f"/kb-recognition-jobs/{job['job_id']}/retry", json={"client_job_id": str(uuid4())})
        assert reason(retried, 422) == "KB_RECOGNITION_SPECIES_INVALID"
        assert tx.called("kb_recognition_retry") == []


def test_koi_job_view_notice_and_former_koi_company():
    def show(koi, include_reasons=True):
        return svc.job_view(koi_row(), actor=ME, view="COMPANY", perms=frozenset({CREATE, REVIEW}), enabled=True,
                            include_reasons=include_reasons, koi=koi)
    detail = show(True)
    assert detail["species_name"] == "锦鲤" and detail["caps"]["retry"] is True
    assert detail["result"]["report_notice"].startswith("疑似二类动物疫病")
    assert detail["result"]["candidates"][0]["detail_available"] is True
    assert show(True, include_reasons=False)["result"]["report_notice"] is None
    former = show(False)   # 公司已不是锦鲤公司
    assert former["caps"]["retry"] is False and former["caps"]["review"] is True
    assert former["result"]["candidates"][0]["detail_available"] is False
    assert former["result"]["candidates"][0]["thumb"] is None
    assert svc.job_view(job_row(), actor=ME, view="COMPANY", perms=frozenset({CREATE}), enabled=True,
                        include_reasons=True)["result"]["report_notice"] is None


def test_review_koi_answer_only_in_koi_company():
    answer = {"verdict": "WRONG", "answer": {"type": "ENTRY", "species_key": "koi", "entry_id": "cev"}}
    def send(koi):
        job = job_row(); tx = FakeTx({REVIEW}, job=job, koi=koi)
        response = make_client(tx, kb_settings=settings()).post(
            BASE + f"/kb-recognition-jobs/{job['job_id']}/reviews", json={"client_command_id": str(uuid4()), **answer})
        return response, tx
    ok, tx = send(True)
    assert ok.status_code == 200 and tx.called("kb_recognition_add_review")[0][4].obj == {
        "type": "ENTRY", "species_key": "koi", "entry_id": "cev", "name": "鲤浮肿病"}
    assert reason(send(False)[0], 422) == "KB_RECOGNITION_ANSWER_INVALID"


def test_koi_company_review_answer_only_koi_entries():
    def send(job, body):
        tx = FakeTx({REVIEW}, job=job, koi=True)
        response = make_client(tx, kb_settings=settings()).post(
            BASE + f"/kb-recognition-jobs/{job['job_id']}/reviews", json={"client_command_id": str(uuid4()), **body})
        return response, tx
    fish_entry = {"verdict": "WRONG", "answer": {"type": "ENTRY", "species_key": "fish", "entry_id": "ich"}}
    assert reason(send(koi_row(), fish_entry)[0], 422) == "KB_RECOGNITION_ANSWER_INVALID"
    # “说对了”确认旧记录自己的鱼类通用候选：照旧允许
    ok, tx = send(job_row(), {"verdict": "CORRECT"})
    assert ok.status_code == 200 and tx.called("kb_recognition_add_review")[0][4].obj == {
        "type": "ENTRY", "species_key": "fish", "entry_id": "ich", "name": "小瓜虫"}


def allowed(method, path):
    """与 tests/admin/test_farm_deployment_assets.allowed 同一写法。"""
    text = (ROOT / "deploy/farm/nginx-farm-route-map.conf.example").read_text()
    block = text.split('map "$request_method:$uri" $huahai_farm_route_allowed {', 1)[1].split("\n}", 1)[0]
    entries = [line.strip() for line in block.splitlines() if line.strip().startswith('"~^')]
    return any(re.fullmatch(line.split('"')[1][2:-1], method + ":" + path) for line in entries)


def test_nginx_lists_six_routes():
    uuid = str(uuid4())
    org = f"/api/iot/farm/v1/organizations/{uuid}"
    for method, path in (
        ("GET", "/kb-recognition/config"), ("GET", "/kb-recognition-jobs"), ("POST", "/kb-recognition-jobs"),
        ("GET", f"/kb-recognition-jobs/{uuid}"), ("POST", f"/kb-recognition-jobs/{uuid}/retry"),
        ("POST", f"/kb-recognition-jobs/{uuid}/reviews"),
    ):
        assert allowed(method, org + path), (method, path)
    assert not allowed("DELETE", org + f"/kb-recognition-jobs/{uuid}")
    assert not allowed("GET", org + "/kb-recognition-jobs/not-a-uuid")


def test_upload_ticket_kb_purpose_validation():
    base = {"client_asset_id": str(uuid4()), "purpose": "KB_RECOGNITION", "byte_size": 100}
    m.UploadTicket(**base, content_type="image/jpeg", sha256="a" * 64)
    for bad in ({"content_type": "application/pdf", "sha256": "a" * 64}, {"content_type": "image/png"}):
        with pytest.raises(ValidationError):
            m.UploadTicket(**base, **bad)
