"""果园摄像头第 2 期 Task 4：后台任务 camera-ai 看照片、例行任务算每日摘要。

前提：本机任务专用测试库已执行 153。任务用运行账号自己开连接，所以造的数据要提交；公司、人员都是本用例新建的，
结束时按公司编号清掉。模型是假的：真的 CameraAiProvider 和计量外壳，只把最底下发请求的函数换掉，
所以 sent 里没有就是真的没发出请求。不读真实密钥、不联网。
"""

import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from billing_fakes import Recorder
from PIL import Image
from psycopg.types.json import Jsonb
from test_camera_routine_postgres import _clean, _owner
from test_farm_postgres import database  # noqa: F401
from test_koi_summary import task_service
from test_orchard_camera_120_postgres import _camera, _company, _insert, _view

from huahai_billing import meter
from huahai_billing.client import Decision
from huahai_iot_farm import camera_ai_prompt as prompts
from huahai_iot_farm import camera_ai_worker, runtime_tasks, task_scopes
from huahai_iot_farm.billing_meter import farm_usage
from huahai_iot_farm.camera_ai_provider import CameraAiProvider, CameraAiSettings
from huahai_iot_farm.camera_ai_worker import camera_ai_once
from huahai_iot_farm.kb_recognition_provider import Price
from huahai_iot_farm.repository import FarmError

BEIJING = timezone(timedelta(hours=8))
YESTERDAY = datetime.now(BEIJING).replace(hour=11, minute=0, second=0, microsecond=0) - timedelta(days=1)
SCREEN, REVIEW = "qwen3.8-flash", "qwen3.8-max-0902"
ENDPOINT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"


def _answer(**changes):
    none = {"程度": "没有", "位置": ""}
    return json.dumps({
        "照片能用": True, "不能用的原因": "", "物候期": "青果", "花量": "", "挂果": "中",
        "大面积落叶": none, "枯梢": none, "落果": none, "风害": none, "可能的病害": [], "说明": "挂果正常",
        **changes,
    }, ensure_ascii=False)


CLEAN = _answer()
LEAF_DROP = _answer(大面积落叶={"程度": "疑似", "位置": "左下角"})


class FakeModel:
    """最底下发请求的函数：按模型给回答；sent 是真正发出去的请求用的模型。"""

    def __init__(self, **answers):
        self.answers, self.sent = answers, []

    def __call__(self, endpoint, token, body, timeout):
        model = json.loads(body)["model"]
        self.sent.append(model)
        answer = self.answers["screen" if model == SCREEN else "review"]
        if answer == "timeout":
            raise TimeoutError
        return json.dumps({
            "model": model, "choices": [{"finish_reason": "stop", "message": {"content": answer}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
        }).encode()


@pytest.fixture
def s(database, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(prompts, "spot_check", lambda photo_id: False)  # 编号是随机的，不固定就会偶尔抽中
    user = uuid4()
    with _owner() as c:
        _insert(c, "farm.business_users", user_id=user, display_name="AI 看图用例")
        farm = _company(c, user, "示例果园")
        _insert(c, "farm.site_settings", station_id=farm.station, organization_id=farm.org,
                business_timezone="Asia/Shanghai", farm_enabled_at=YESTERDAY)
        farm.camera = _camera(c, farm)
        farm.view = _view(c, farm, farm.camera)
        _insert(c, "farm.field_profiles", organization_id=farm.org, unit_id=farm.field, crop_code="longan",
                updated_by=user)
    photos, key = tmp_path / "photos", tmp_path / "model.key"
    photos.mkdir(mode=0o750)
    key.write_text("placeholder-not-a-key\n")
    key.chmod(0o600)
    service = task_service(database, tmp_path / "private")
    service.camera_storage_root = photos.resolve()
    scene = SimpleNamespace(farm=farm, user=user, service=service, root=photos, key=key)
    use(scene, FakeModel(screen=CLEAN, review=CLEAN))
    scene.billing = Recorder()
    meter.configure(scene.billing)
    try:
        yield scene
    finally:
        meter.configure(None)
        _clean([farm.org], user)


def use(s, model):
    s.model = model
    s.service.camera_ai_provider = CameraAiProvider(
        CameraAiSettings(ENDPOINT, "https://dashscope.aliyuncs.com", Path(s.key), SCREEN, REVIEW,
                         {SCREEN: Price(Decimal("0.8"), Decimal("2.7")),
                          REVIEW: Price(Decimal("12"), Decimal("36"))}),
        transport=meter.metered_transport(model, read_usage=farm_usage),
    )


def photo(s, minute=0, received=None, content=None, sha256=None):
    """属主造一张 AI 轮次的照片，文件放进照片目录。minute 越大拍得越晚。"""
    if content is None:
        buffer = io.BytesIO()
        Image.effect_noise((64, 48), 50).convert("RGB").save(buffer, "JPEG")
        content = buffer.getvalue()
    farm = s.farm
    with _owner() as c:
        found = c.execute("SELECT round_id FROM farm.camera_rounds WHERE gateway_id=%s AND scheduled_at=%s",
                          (farm.gateway, YESTERDAY)).fetchone()
        round_id = (found or _insert(
            c, "farm.camera_rounds", organization_id=farm.org, gateway_id=farm.gateway,
            scheduled_at=YESTERDAY, ai_round=True, expected_views=Jsonb([])))["round_id"]
        asset = _insert(
            c, "farm.media_assets", organization_id=farm.org, uploaded_by=s.user, client_asset_id=uuid4(),
            content_type="image/jpeg", byte_size=len(content), upload_purpose="CAMERA_PHOTO")["asset_id"]
        captured = YESTERDAY + timedelta(minutes=minute)
        row = _insert(
            c, "farm.camera_photos", organization_id=farm.org, gateway_id=farm.gateway,
            camera_id=farm.camera["camera_id"], view_id=farm.view["view_id"], unit_id=farm.field,
            round_id=round_id, kind="DAY_ROUND", captured_at=captured, received_at=received or captured,
            asset_id=asset, sha256=sha256 or hashlib.sha256(content).hexdigest(), width=64, height=48)
    (s.root / str(asset)).write_bytes(content)
    return row["photo_id"]


def look(s):
    return task_scopes.execute(
        s.service, {"organization_id": s.farm.org, "station_id": None},
        lambda actor, company, station: camera_ai_once(
            s.service, {"user_id": actor, "_independent_runtime_task": True}, company))


def rows(s):
    with _owner() as c:
        return c.execute("SELECT * FROM farm.camera_ai_judgments WHERE organization_id=%s "
                         "ORDER BY created_at", (s.farm.org,)).fetchall()


def brief(s):
    return [(r["photo_id"], r["role"], r["status"], r["error_code"]) for r in rows(s)]


def tamper(sql, params):
    with _owner() as c:
        c.execute("SET LOCAL session_replication_role=replica")
        c.execute(sql, params)


def claim(s, photo_id, minutes_ago=0):
    tamper("INSERT INTO farm.camera_ai_claims(photo_id,pass_no,organization_id,claimed_at) "
           "VALUES(%s,1,%s,clock_timestamp()-make_interval(mins=>%s))", (photo_id, s.farm.org, minutes_ago))


def test_screen_then_review_are_two_fixed_rows(s):
    one = photo(s)
    use(s, FakeModel(screen=LEAF_DROP, review=CLEAN))
    assert look(s) == {"calls": 2, "judged": 2}
    assert s.model.sent == [SCREEN, REVIEW]
    first, second = rows(s)
    assert (first["role"], first["next_step"], first["model"]) == ("SCREEN", "REVIEW", SCREEN)
    assert (second["role"], second["next_step"], second["model"]) == ("REVIEW", None, REVIEW)
    assert first["result"]["leaf_drop"] == {"level": "SUSPECTED", "where": "左下角"}
    assert second["result"]["leaf_drop"]["level"] == "NONE"
    assert first["raw_text"] == LEAF_DROP and first["cost_yuan"] == Decimal("0.001340")
    assert [(r["key"].feature, r["key"].source_id, r["key"].attempt, r["object_ids"], r["outcome"])
            for r in s.billing.report_calls] == [
        ("ORCHARD_CAMERA", str(one), n, [str(s.farm.field)], "SUCCEEDED") for n in (1, 2)]
    for role, error in (("huahai_farm_runtime", psycopg.errors.InsufficientPrivilege),
                        ("huahai_owner", psycopg.errors.RaiseException)):
        with _owner() as c, pytest.raises(error):
            c.execute(f"SET LOCAL ROLE {role}")
            c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(s.farm.org),))
            c.execute("UPDATE farm.camera_ai_judgments SET raw_text='x'")
    assert look(s) == {"calls": 0, "judged": 0}


def test_clean_photo_is_screened_once(s):
    photo(s)
    look(s)
    look(s)
    assert s.model.sent == [SCREEN]
    assert [(r["status"], r["next_step"]) for r in rows(s)] == [("SUCCEEDED", None)]


def test_spot_check_uses_review_model(s, monkeypatch):
    monkeypatch.setattr(prompts, "spot_check", lambda photo_id: True)
    photo(s)
    look(s)
    assert s.model.sent == [SCREEN, REVIEW]
    assert [r["role"] for r in rows(s)] == ["SCREEN", "SPOT"]


def test_invalid_goes_to_review_then_stops(s):
    photo(s)
    use(s, FakeModel(screen="坏\x00的\ud800", review="长" * 20001))
    look(s)
    look(s)
    assert s.model.sent == [SCREEN, REVIEW]
    first, second = rows(s)
    assert {first["status"], second["status"]} == {"INVALID_RESULT"} and first["next_step"] == "REVIEW"
    # 库里存不进的字符换掉、太长的截断，但原话、模型名、用量和成本都留着
    assert first["raw_text"] == "坏\ufffd的\ufffd" and len(second["raw_text"]) == 20000
    assert (first["model_reported"], first["input_tokens"], first["output_tokens"]) == (SCREEN, 1000, 200)
    assert first["cost_yuan"] == Decimal("0.001340")
    assert [r["outcome"] for r in s.billing.report_calls] == ["REJECTED", "REJECTED"]


def test_quota_exhausted_is_recorded_and_not_retried(s):
    first = photo(s)
    s.billing.deny = "QUOTA_EXHAUSTED"
    assert look(s) == {"calls": 0, "judged": 1}
    # 先问时放行、真要发时才被拒：已经占位了，也要记“没调”，不能等 10 分钟后被当成中断
    second = photo(s, 1)
    s.billing.check = lambda **_: Decision(True, "ENFORCE", None, True)
    assert look(s) == {"calls": 0, "judged": 1}
    expected = [(p, "SCREEN", "NOT_RUN", "CAMERA_AI_QUOTA_EXHAUSTED") for p in (first, second)]
    assert brief(s) == expected and s.model.sent == []
    s.billing.deny = None
    look(s)
    assert brief(s) == expected and s.model.sent == []


def test_review_denied_keeps_screening(s):
    photo(s)
    use(s, FakeModel(screen=LEAF_DROP, review=CLEAN))
    allow = s.billing.check

    def check(**call):
        s.billing.deny = "EXPIRED" if s.model.sent else None
        return allow(**call)

    s.billing.check = check
    look(s)
    assert s.model.sent == [SCREEN]
    assert [(r["role"], r["status"], r["error_code"]) for r in rows(s)] == [
        ("SCREEN", "SUCCEEDED", None), ("REVIEW", "NOT_RUN", "CAMERA_AI_EXPIRED")]


def test_killed_during_call_is_not_repeated(s, monkeypatch):
    one = photo(s)
    claim(s, one, minutes_ago=11)
    look(s)
    assert s.model.sent == [REVIEW]
    first, second = rows(s)
    assert (first["status"], first["error_code"], first["next_step"]) == (
        "FAILED", "CAMERA_AI_INTERRUPTED", "REVIEW")
    assert (second["role"], second["status"]) == ("REVIEW", "SUCCEEDED")

    # 发请求前一刻：占位被别的进程抢走，或者占位没提交成功，都不发请求、不写结论
    provider, connect = s.service.camera_ai_provider, s.service.repository.connect_factory
    original = provider.look
    two = photo(s, 1)

    def beaten(**call):
        claim(s, two)
        return original(**call)

    monkeypatch.setattr(provider, "look", beaten)
    assert look(s) == {"calls": 0, "judged": 0}

    def unreachable():
        raise psycopg.OperationalError("模拟数据库连不上")

    def broken(**call):
        s.service.repository.connect_factory = unreachable
        try:
            return original(**call)
        finally:
            s.service.repository.connect_factory = connect

    photo(s, 2)
    monkeypatch.setattr(provider, "look", broken)
    assert look(s)["calls"] == 0
    assert s.model.sent == [REVIEW] and len(rows(s)) == 2


@pytest.mark.parametrize("committed", [False, True])
def test_paid_answer_survives_a_dropped_connection(s, monkeypatch, committed):
    """模型答完、写结论时断线：隔几秒再写，付过钱的结论不丢。committed：其实已经写进去了，只是没收到回话。"""
    waits, real, dropped = [], s.service.run, []

    def run(actor, org, operation, **kwargs):
        paid = len(s.model.sent) == 1 and not dropped
        if paid:
            dropped.append(1)
            if committed:
                real(actor, org, operation, **kwargs)
            raise FarmError("RETRYABLE_UNAVAILABLE", "断线", 503)
        return real(actor, org, operation, **kwargs)

    monkeypatch.setattr(camera_ai_worker, "_sleep", waits.append)
    monkeypatch.setattr(s.service, "run", run)
    one = photo(s)
    assert look(s) == {"calls": 1, "judged": 1}
    assert dropped and waits == [2]
    assert brief(s) == [(one, "SCREEN", "SUCCEEDED", None)]
    assert [r["outcome"] for r in s.billing.report_calls] == ["SUCCEEDED"]


@pytest.mark.parametrize("code", ["RETRYABLE_UNAVAILABLE", "VALIDATION_FAILED"])
def test_unwritable_answers_stop_the_round(s, monkeypatch, code):
    """结论一直写不进：只花一次钱就停，不接着拿下一张。"""
    waits, real = [], s.service.run

    def run(actor, org, operation, **kwargs):
        if s.model.sent and ".judge." in operation.__qualname__:  # 占位照样写得进，只有结论写不进
            raise FarmError(code, "写不进", 503)
        return real(actor, org, operation, **kwargs)

    monkeypatch.setattr(camera_ai_worker, "_sleep", waits.append)
    monkeypatch.setattr(s.service, "run", run)
    photo(s)
    photo(s, 1)
    assert look(s) == {"calls": 1, "judged": 0, "state": "failed"}
    assert s.model.sent == [SCREEN] and brief(s) == []
    assert sum(waits) <= 60 and bool(waits) is (code == "RETRYABLE_UNAVAILABLE")


def test_outage_backs_off(s):
    photos = [photo(s, n) for n in range(5)]
    use(s, FakeModel(screen="timeout", review="timeout"))

    def later(minutes):
        tamper("UPDATE farm.camera_ai_judgments SET created_at=created_at-make_interval(mins=>%s) "
               "WHERE organization_id=%s", (minutes, s.farm.org))

    assert look(s) == {"calls": 1, "judged": 1, "state": "failed"}
    assert look(s) == {"calls": 0, "judged": 0, "state": "waiting"}
    later(10)
    look(s)
    later(11)
    assert look(s)["state"] == "waiting"
    later(9)
    look(s)
    later(40)
    look(s)
    assert s.model.sent == [SCREEN] * 4
    assert brief(s) == [(p, "SCREEN", "FAILED", "CAMERA_AI_PROVIDER_TIMEOUT") for p in reversed(photos[1:])]
    later(80)
    use(s, FakeModel(screen=CLEAN, review=CLEAN))
    assert look(s) == {"calls": 5, "judged": 5}
    assert {r["photo_id"] for r in rows(s) if r["status"] == "SUCCEEDED"} == set(photos)


def test_crop_missing_or_unsupported(s):
    def crop(sql, *params):
        with _owner() as c:
            c.execute(sql + " WHERE unit_id=%s", (*params, s.farm.field))

    crop("UPDATE farm.field_profiles SET crop_code=%s", "agarwood")
    photo(s)
    look(s)
    crop("DELETE FROM farm.field_profiles")
    photo(s, 1)
    look(s)
    assert [(r["status"], r["error_code"]) for r in rows(s)] == [
        ("NOT_RUN", "CAMERA_AI_CROP_UNSUPPORTED"), ("NOT_RUN", "CAMERA_AI_CROP_MISSING")]
    assert s.model.sent == []


def test_backlog_newest_first_and_capped(s):
    photos = [photo(s, n) for n in range(25)]
    photo(s, 30, received=datetime.now(BEIJING) - timedelta(days=8))
    assert look(s) == {"calls": 20, "judged": 20}
    assert [r["photo_id"] for r in rows(s)] == photos[:4:-1]
    assert look(s) == {"calls": 5, "judged": 5}
    assert len(rows(s)) == 25


def test_daily_limit_stops_calling(s, monkeypatch, caplog):
    """盒子出错反复传照片时，一家公司一天最多调这么多次，剩下的明天再看。"""
    monkeypatch.setattr(camera_ai_worker, "MAX_DAILY_CALLS", 2)
    for n in range(3):
        photo(s, n)
    assert look(s) == {"calls": 2, "judged": 2}
    for _ in range(2):  # 一分钟跑一轮，调满只在当时记一次日志
        assert look(s) == {"calls": 0, "judged": 0, "state": "daily_limit"}
    assert caplog.text.count("今天已调满") == 1
    tamper("UPDATE farm.camera_ai_claims SET claimed_at=claimed_at-interval '1 day' WHERE organization_id=%s",
           (s.farm.org,))
    assert look(s) == {"calls": 1, "judged": 1}


def test_bad_file_does_not_block_others(s):
    buffer = io.BytesIO()
    Image.effect_noise((640, 480), 50).convert("RGB").save(buffer, "JPEG")
    good = photo(s, 0)
    changed = photo(s, 1, sha256="0" * 64)
    half = photo(s, 2, content=buffer.getvalue()[: len(buffer.getvalue()) // 2])
    s.root.rename(s.root.with_name("gone"))
    assert look(s) == {"calls": 0, "judged": 0, "state": "failed"}
    assert rows(s) == []
    s.root.with_name("gone").rename(s.root)
    look(s)
    assert brief(s) == [(half, "SCREEN", "NOT_RUN", "CAMERA_AI_PHOTO_INVALID"),
                        (changed, "SCREEN", "NOT_RUN", "CAMERA_AI_PHOTO_INVALID"),
                        (good, "SCREEN", "SUCCEEDED", None)]
    assert s.model.sent == [SCREEN]


def test_disabled_does_nothing(s):
    claim(s, photo(s), minutes_ago=11)
    s.service.camera_ai_provider = None
    assert look(s) == {"calls": 0, "judged": 0, "state": "disabled"}
    assert rows(s) == []


def test_routine_seals_past_days(s):
    # 大前天收到的照片：凌晨 2 点前跑，前天那条也已经该有了
    photo(s, received=YESTERDAY - timedelta(days=2))
    result = task_scopes.execute(
        s.service, {"organization_id": s.farm.org, "station_id": None},
        lambda actor, company, station: runtime_tasks.run_once(
            s.service, "camera-routine", interval_seconds=300, actor_id=actor, company_id=company))
    with _owner() as c:
        days = c.execute(
            "SELECT day,photo_count,day=farm._camera_evidence_last_day(clock_timestamp()) AS latest "
            "FROM farm.camera_evidence_days WHERE organization_id=%s ORDER BY day", (s.farm.org,)).fetchall()
    assert days[0]["day"] == (YESTERDAY - timedelta(days=2)).date() and days[0]["photo_count"] == 1
    assert days[-1]["latest"] and result["days_sealed"] == len(days)
