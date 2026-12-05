"""锦鲤品相评分 Task 4：发起评分、读结果、鱼详情里的分数（计划约定 A、E）。

前提：本地专用测试库已执行 next/048；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
评分进程用两条连接模拟：报到（farm.koi_score_beat）和交结果（farm.koi_score_finish）走运行账号连接
（会话用户就是 huahai_farm_runtime，即系统任务身份）；取任务不用 koi_score_claim（它取全库最早一条，
库里可能有别的用例留下的排队行），而是由属主连接按 score_id 直接把那一条改成 RUNNING 并给令牌。
每条用例开始和结束都清掉演练公司的评分记录和评分进程报到行。只测主流程和权限。
"""

import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from koi_fixtures import koi_clients, koi_company, owner  # noqa: F401
from psycopg.types.json import Jsonb
from test_farm_postgres import ORG_PATH, I, clients, database  # noqa: F401
from test_koi_fish_photos_postgres import NOW, PHOTOS, jpeg, member, register, upload
from test_koi_fish_postgres import create, reason, wipe
from test_koi_fish_records_postgres import detail, fish_in, ponds, post  # noqa: F401
from test_koi_fish_video_postgres import register_video, video

ROOT = Path(__file__).resolve().parents[2]
MODEL = "koi-rank-20261205"
READY = {"KOHAKU": [[8, 95]]}
TAKEN_DAY = "2026-11-26"  # NOW 在基地时区（Asia/Shanghai）的日期


def _clear_scores():
    with owner() as c:
        c.execute("DELETE FROM farm.koi_photo_scores WHERE organization_id=%s", (I["organization_id"],))
        c.execute("DELETE FROM farm.koi_score_worker")


@pytest.fixture
def scores_clean():
    """先于 ponds 清评分记录：照片表被评分记录引用，留着旧行时 ponds 里的 wipe() 删不掉照片。"""
    _clear_scores()
    yield
    _clear_scores()


@pytest.fixture
def env(scores_clean, ponds):
    """同 test_koi_fish_photos_postgres.env：记下上传的素材；结束时先清评分记录，再清鱼档案和素材行。"""
    assets = []
    ponds["assets"] = assets
    yield ponds
    _clear_scores()
    wipe()
    with owner() as c:
        c.execute("DELETE FROM farm.media_assets WHERE asset_id=ANY(%s::uuid[])", (assets,))


def runtime():
    return psycopg.connect((ROOT / ".local/farm-dev/runtime-dsn").read_text().strip(), autocommit=True)


def beat(supported, model=MODEL):
    with runtime() as c:
        c.execute("SELECT farm.koi_score_beat(%s,%s)", (model, Jsonb(supported)))


def finish_as_worker(score_id, *, score=None, band=None, reference_count=150, state=None, **extra):
    """模拟评分进程：把这一条改成 RUNNING 并给令牌，再以系统任务身份交结果。"""
    token = str(uuid4())
    with owner() as c:
        c.execute(
            """UPDATE farm.koi_photo_scores SET state='RUNNING',lease_token=%s,
 lease_until=clock_timestamp()+interval '10 minutes',started_at=clock_timestamp() WHERE score_id=%s""",
            (token, score_id),
        )
    if state is None:
        result = {"state": "SUCCEEDED", "score": score, "band": band, "reference_count": reference_count,
                  "raw_score": 0.9, "elapsed_ms": 1000}
    else:
        result = {"state": state, "elapsed_ms": 1000, **extra}
    with runtime() as c:
        finished = c.execute("SELECT farm.koi_score_finish(%s,%s,%s)", (score_id, token, Jsonb(result)))
        assert finished.fetchone()[0]


def photo_with_length(client, env, fish_id, length=45, taken_at=NOW):
    asset = upload(client, env, jpeg(200 + len(env["assets"]), 200))
    return register(client, fish_id, [asset], length_cm=length, taken_at=taken_at).json()["data"]["photo_id"]


def request_score(client, photo_id, expect=201):
    response = client.post(f"{PHOTOS}/{photo_id}/scores", json={"command_id": str(uuid4())})
    if expect is not None:
        assert response.status_code == expect, response.text
    return response


def get_score_raw(client, photo_id):
    return client.get(f"{PHOTOS}/{photo_id}/score")


def get_score(client, photo_id):
    response = get_score_raw(client, photo_id)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_request_then_result_shows_in_detail(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo = photo_with_length(admin, env, fish_id)
    beat(READY)
    view = request_score(admin, photo).json()["data"]
    assert view["state"] == "QUEUED" and view["length_cm"] == 45.0 and view["current_model"] is True
    assert view["photo_id"] == photo and view["model_version"] == MODEL and view["length_stale"] is False
    # 新命令编号也不重复建
    assert request_score(admin, photo).json()["data"]["score_id"] == view["score_id"]
    with owner() as c:
        fish, variety, length = c.execute(
            "SELECT fish_id::text,variety,length_cm FROM farm.koi_photo_scores WHERE score_id=%s",
            (view["score_id"],),
        ).fetchone()
    assert (fish, variety, float(length)) == (fish_id, "KOHAKU", 45.0)
    finish_as_worker(view["score_id"], score=82, band="TOP25", reference_count=153)
    got = get_score(admin, photo)
    assert got["score"]["score"] == 82 and got["score"]["band_label"] == "前 25%" and got["available"] is True
    assert got["score"]["reference_count"] == 153 and got["score"]["state"] == "SUCCEEDED"
    assert got["variety_label"] == "紅白" and got["length_cm"] == 45.0 and got["can_manage"] is True
    assert got["fish_id"] == fish_id and got["score"]["reject_reasons"] == []
    assert got["score"]["failure_text"] is None
    d = detail(admin, fish_id)
    assert d["scoring"] == {"available": True, "model_version": MODEL}
    assert d["photos"][0]["score"]["score"] == 82
    assert d["score_trend"] == [
        {"date": TAKEN_DAY, "score": 82, "band": "TOP25", "band_label": "前 25%",
         "photo_count": 1, "model_version": MODEL, "current_model": True}
    ]
    assert "probab" not in json.dumps(d).lower() and "概率" not in json.dumps(d, ensure_ascii=False)
    assert "probab" not in json.dumps(got).lower() and "概率" not in json.dumps(got, ensure_ascii=False)


def test_same_day_photos_are_averaged(koi_clients, env):
    """同一天两张：80 和 85 → 一项，82.5 四舍五入为 83，photo_count 2，档位按 83 → TOP25。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    beat(READY)
    first = photo_with_length(admin, env, fish_id, taken_at="2026-11-26T09:00:00+08:00")
    second = photo_with_length(admin, env, fish_id, length=46, taken_at="2026-11-26T15:00:00+08:00")
    finish_as_worker(request_score(admin, first).json()["data"]["score_id"], score=80, band="TOP25")
    finish_as_worker(request_score(admin, second).json()["data"]["score_id"], score=85, band="TOP25")
    assert detail(admin, fish_id)["score_trend"] == [
        {"date": TAKEN_DAY, "score": 83, "band": "TOP25", "band_label": "前 25%",
         "photo_count": 2, "model_version": MODEL, "current_model": True}
    ]


def test_length_change_marks_stale_and_allows_rescore(koi_clients, env):
    """Review Focus 2：评完 45cm 后改成 50cm——旧分数标“体长已改”，按新体长新建一条。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo = photo_with_length(admin, env, fish_id)
    beat(READY)
    first = request_score(admin, photo).json()["data"]
    finish_as_worker(first["score_id"], score=70, band="TOP50")
    post(admin, f"{PHOTOS}/{photo}/length", length_cm=50)
    assert get_score(admin, photo)["score"]["length_stale"] is True
    assert detail(admin, fish_id)["photos"][0]["score"]["length_stale"] is True
    again = request_score(admin, photo).json()["data"]
    assert again["score_id"] != first["score_id"]
    assert again["length_cm"] == 50.0 and again["state"] == "QUEUED"
    assert again["length_stale"] is False


def test_length_changed_back_shows_matching_score(koi_clients, env):
    """45cm 评完 → 改 50cm 再评 → 改回 45cm：去重返回旧的 45cm 那条，
    评分页、鱼详情、走势也都取它，不再标体长已改。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo = photo_with_length(admin, env, fish_id)
    beat(READY)
    first = request_score(admin, photo).json()["data"]
    finish_as_worker(first["score_id"], score=70, band="TOP50")
    post(admin, f"{PHOTOS}/{photo}/length", length_cm=50)
    second = request_score(admin, photo).json()["data"]
    finish_as_worker(second["score_id"], score=90, band="TOP10")
    post(admin, f"{PHOTOS}/{photo}/length", length_cm=45)
    again = request_score(admin, photo).json()["data"]
    assert again["score_id"] == first["score_id"] and again["length_stale"] is False
    got = get_score(admin, photo)["score"]
    assert got["score_id"] == first["score_id"] and got["score"] == 70 and got["length_stale"] is False
    d = detail(admin, fish_id)
    assert d["photos"][0]["score"]["score_id"] == first["score_id"]
    assert d["photos"][0]["score"]["length_stale"] is False
    assert [item["score"] for item in d["score_trend"]] == [70]


def test_precheck_errors(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo = photo_with_length(admin, env, fish_id)
    # 评分进程没报到
    response = request_score(admin, photo, 503)
    assert reason(response) == "KOI_SCORING_UNAVAILABLE" and "评分服务暂不可用" in response.text
    beat(READY)
    gold = create(admin, env["one"], variety="KINGINRIN")["data"]["fish_id"]
    response = request_score(admin, photo_with_length(admin, env, gold), 409)
    assert reason(response) == "KOI_SCORE_VARIETY_UNSUPPORTED"
    response = request_score(admin, photo_with_length(admin, env, fish_id, length=None), 409)
    assert reason(response) == "KOI_SCORE_LENGTH_REQUIRED"
    response = request_score(admin, photo_with_length(admin, env, fish_id, length=120), 409)
    assert reason(response) == "KOI_SCORE_SIZE_UNSUPPORTED"
    clip = register_video(admin, fish_id, list(video(admin, env))).json()["data"]["photo_id"]
    assert "视频不能评分" in request_score(admin, clip, 422).text
    request_score(admin, uuid4(), 404)
    # 本公司排队 5 张后第 6 张 409
    request_score(admin, photo)
    for _ in range(4):
        request_score(admin, photo_with_length(admin, env, fish_id))
    response = request_score(admin, photo_with_length(admin, env, fish_id), 409)
    assert reason(response) == "KOI_SCORE_QUEUE_FULL"


def test_failed_can_retry_and_rejected_shows_reasons(koi_clients, env):
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    beat(READY)
    photo = photo_with_length(admin, env, fish_id)
    first = request_score(admin, photo).json()["data"]
    finish_as_worker(first["score_id"], state="FAILED", failure_code="TIMEOUT")
    failed = get_score(admin, photo)["score"]
    assert failed["state"] == "FAILED" and failed["failure_text"] == "评分没有完成，请稍后重试"
    assert request_score(admin, photo).json()["data"]["score_id"] != first["score_id"]
    other = photo_with_length(admin, env, fish_id)
    rejected = request_score(admin, other).json()["data"]
    finish_as_worker(rejected["score_id"], state="REJECTED", reasons=["TOUCHES_BORDER"])
    assert get_score(admin, other)["score"]["reject_reasons"] == [
        {"code": "TOUCHES_BORDER", "text": "鱼没有拍完整，碰到了照片边缘"}
    ]
    assert request_score(admin, other).json()["data"]["score_id"] == rejected["score_id"]


def test_permissions(database, tmp_path, koi_clients, env):
    """Review Focus 4：别的鱼池、别的公司 404 / 403；只能看的人能看不能发起；作废后 404。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo = photo_with_length(admin, env, fish_id)
    beat(READY)
    other_pool, *_ = member(database, tmp_path, env, scoped=True)  # 只负责别的鱼池
    assert request_score(other_pool, photo, expect=None).status_code == 404
    assert get_score_raw(other_pool, photo).status_code == 404
    outsider, *_ = member(database, tmp_path, env, organization_id=I["other_organization_id"])
    assert request_score(outsider, photo, expect=None).status_code in (403, 404)
    assert get_score_raw(outsider, photo).status_code in (403, 404)
    viewer = koi_clients.viewer  # 只看：有 photos.read，没有 koi.fish.manage
    assert request_score(viewer, photo, expect=None).status_code == 403
    seen = get_score_raw(viewer, photo)
    assert seen.status_code == 200 and seen.json()["data"]["can_manage"] is False
    post(admin, f"{PHOTOS}/{photo}/voids")
    assert get_score_raw(admin, photo).status_code == 404
    assert request_score(admin, photo, expect=None).status_code == 404


def test_service_down_keeps_old_results(koi_clients, env):
    """Review Focus 5：评分进程 3 分钟没心跳——详情 available=false，已有分数仍在，发起评分 503。"""
    admin = koi_clients.admin
    fish_id = fish_in(admin, env)
    photo = photo_with_length(admin, env, fish_id)
    beat(READY)
    finish_as_worker(request_score(admin, photo).json()["data"]["score_id"], score=91, band="TOP10")
    with owner() as c:
        c.execute("UPDATE farm.koi_score_worker SET beat_at=clock_timestamp()-interval '3 minutes'")
    d = detail(admin, fish_id)
    assert d["scoring"] == {"available": False, "model_version": MODEL}
    assert d["photos"][0]["score"]["score"] == 91 and d["photos"][0]["score"]["band_label"] == "前 10%"
    assert get_score(admin, photo)["available"] is False
    response = request_score(admin, photo_with_length(admin, env, fish_id), 503)
    assert reason(response) == "KOI_SCORING_UNAVAILABLE"
