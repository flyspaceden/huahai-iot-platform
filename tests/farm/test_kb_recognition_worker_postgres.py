"""AI 拍照识别 Task 7（真库）：后台识别进程的主流程、权限变化不调用、照片校验、结果无效、
自动换后备 (a)～(g)、进程被杀后的清扫、重新识别、开关关着不认领。

在 people_scene 的 scene 上（每个用例一家新公司 + 真实 HTTP + huahai_farm_runtime；
私有目录 = tmp_path，0700）；
照片走真实三步上传；模型是假的（按模型名给行为、记录真正发出的调用），不读密钥、不联网。
认领是跨公司的：每个用例开始前、结束后由 owner 把库里所有未结束的识别任务收成终态
（只动测试库里的残留排队行），免得别的用例留下的排队任务被领走；用例建的数据留在各自的演练公司里，不影响后续运行。
前提：本地专用测试库已执行 090、091、092。"""

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from billing_fakes import Recorder
from people_scene import data, new_phone, owner, scene  # noqa: F401
from test_kb_recognition_api_postgres import deny, upload

from huahai_billing import meter
from huahai_billing.client import CallKey, Decision
from huahai_iot_farm import kb_recognition_knowledge as kb
from huahai_iot_farm import kb_recognition_worker as worker
from huahai_iot_farm.billing_meter import farm_usage
from huahai_iot_farm.kb_recognition_provider import (
    KbProviderError,
    KbRecognitionProvider,
    KbRecognitionSettings,
    Price,
    ProviderReply,
    Usage,
)

PRIMARY, FALLBACK = "qwen3.8-flash", "qwen4-35b-a3b"
PRICES = {PRIMARY: Price(Decimal("0.8"), Decimal("2.7")), FALLBACK: Price(Decimal("0.4"), Decimal("2.4"))}
USAGE = Usage(1000, 600, 200)
FALLBACK_MESSAGE = "第一次识别没有成功，正在换用备用模型再识别一次"


def settings(model=PRIMARY, fallback=FALLBACK, prices=PRICES):
    return KbRecognitionSettings(
        endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        allowed_origin="https://dashscope.aliyuncs.com", key_file=Path("/nonexistent/placeholder"),
        model=model, fallback_model=fallback, prices=prices,
    )


ENTRY = kb.snapshot("fish").entries[0]


def reply(kind):
    if kind == "ok":
        body = {"outcome": "CANDIDATES", "image_kind": "MICROSCOPE", "image_clear": True,
                "candidates": [{"entry_id": ENTRY.entry_id, "likelihood": "HIGH", "reason": "鳃上白点"}]}
    elif kind == "outside":
        body = {"outcome": "CANDIDATES", "candidates": [
            {"entry_id": "not-in-library", "likelihood": "HIGH", "reason": "编的"}]}
    else:
        body = {"outcome": kind, "image_kind": "PHONE_PHOTO", "image_clear": kind != "UNCLEAR",
                "candidates": [], "no_match_reason": "看不出"}
    return ProviderReply(json.dumps(body, ensure_ascii=False), USAGE)


class FakeProvider:
    """按模型名给行为；calls 只记真正发出的调用（on_attempt_started 成功之后）。"""

    def __init__(self, **behaviors):
        self.behaviors, self.calls = behaviors, []

    def recognize(self, *, model, prompt, images, on_attempt_started):
        assert prompt and 1 <= len(images) <= 3 and all(type(i) is bytes and i for i in images)
        on_attempt_started()
        self.calls.append(model)
        behavior = self.behaviors[model]
        if behavior == "timeout":
            raise KbProviderError("KB_RECOGNITION_PROVIDER_TIMEOUT", True, "UNKNOWN")
        if behavior == "kill":
            raise SystemExit("模拟进程被杀")
        return reply(behavior)


def _settle_leftovers():
    with owner() as c:
        c.execute(
            "UPDATE farm.kb_recognition_jobs SET state=CASE WHEN attempt_started_at IS NULL "
            "THEN 'FAILED_BEFORE_ATTEMPT' ELSE 'UNKNOWN' END,error_code='KB_RECOGNITION_WORKER_FAILED',"
            "finished_at=now() WHERE state IN ('QUEUED','RUNNING')"
        )


@pytest.fixture
def s(scene):  # noqa: F811
    _settle_leftovers()
    scene.service = scene.app.state.farm_service
    scene.service.kb_recognition_settings = settings()
    scene.person("养殖员", "FARMER", phone=new_phone(), scopes=[("unit", scene.ids.units["east"][0])])
    scene.farmer = scene.client("养殖员")
    yield scene
    _settle_leftovers()


def use(s, provider, worker_settings=None):
    s.service.kb_recognition_provider = provider
    if worker_settings is not None:
        s.service.kb_recognition_settings = worker_settings


def create(s, **api_settings):
    """以 API 当时的配置建任务（冻结主 / 后备模型）。"""
    worker_settings = s.service.kb_recognition_settings
    s.service.kb_recognition_settings = settings(**api_settings)
    asset = upload(s, s.farmer)
    job = data(s.farmer.post(s.path("/kb-recognition-jobs"), json={
        "client_job_id": str(uuid4()), "species_key": "fish", "asset_ids": [asset],
        "unit_id": s.ids.units["east"][0],
    }), 201)
    s.service.kb_recognition_settings = worker_settings
    return job["job_id"], asset


def row(job):
    with owner() as c:
        return c.execute("SELECT * FROM farm.kb_recognition_jobs WHERE job_id=%s", (job,)).fetchone()


def usage(job):
    with owner() as c:
        return c.execute(
            "SELECT attempt_no,model,outcome,input_price,output_price,cost_yuan "
            "FROM farm.model_usage_records WHERE feature_code='KB_RECOGNITION' AND source_id=%s "
            "ORDER BY attempt_no",
            (job,),
        ).fetchall()


def detail(s, job, client=None):
    return data((client or s.farmer).get(s.path(f"/kb-recognition-jobs/{job}")))


def cost(inp, out):
    total = Decimal(USAGE.input_tokens) * inp + Decimal(USAGE.output_tokens) * out
    return round(total / Decimal(1_000_000), 6)


def test_success_path_stores_result_and_one_usage(s):
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: "ok"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    got = row(job)
    assert got["state"] == "SUCCEEDED" and got["knowledge_version"]
    assert got["provider"] == "BAILIAN" and got["prompt_version"] == kb.PROMPT_VERSION
    assert detail(s, job)["result"]["candidates"][0]["name"] == ENTRY.name
    [record] = usage(job)
    assert record["outcome"] == "SUCCEEDED" and record["model"] == PRIMARY
    assert record["cost_yuan"] == cost(Decimal("0.8"), Decimal("2.7"))
    assert fake.calls == [PRIMARY]
    assert worker.run_once(s.service) is False


def test_f_permission_changed_before_first_attempt_no_call_at_all(s):
    # 同时覆盖 test_revoked_initiator_fails_before_attempt_without_call（Review Focus 2）
    job, _ = create(s)
    deny(s, "养殖员", "kb_recognition.create")
    fake = FakeProvider(**{PRIMARY: "ok", FALLBACK: "ok"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    got = row(job)
    assert (got["state"], got["error_code"]) == ("FAILED_BEFORE_ATTEMPT", "KB_RECOGNITION_PERMISSION_CHANGED")
    assert fake.calls == [] and usage(job) == []
    assert worker.run_once(s.service) is False


def test_tampered_file_fails_before_attempt(s):
    job, asset = create(s)
    (s.service.private_storage_root / asset).write_bytes(b"tampered")
    fake = FakeProvider(**{PRIMARY: "ok", FALLBACK: "ok"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    got = row(job)
    assert (got["state"], got["error_code"]) == ("FAILED_BEFORE_ATTEMPT", "KB_RECOGNITION_INPUT_INVALID")
    assert fake.calls == [] and usage(job) == []


def test_invalid_model_output_is_invalid_result_with_usage(s):
    job, _ = create(s, fallback=None)
    fake = FakeProvider(**{PRIMARY: "outside"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    got = row(job)
    assert (got["state"], got["error_code"]) == ("INVALID_RESULT", "KB_RECOGNITION_RESULT_INVALID")
    assert [u["outcome"] for u in usage(job)] == ["SUCCEEDED"]
    assert detail(s, job)["result"] is None


def test_a_primary_timeout_then_fallback_succeeds(s):
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: "timeout", FALLBACK: "ok"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "QUEUED"
    assert detail(s, job)["message"] == FALLBACK_MESSAGE
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "SUCCEEDED"
    assert detail(s, job, s.client("platform"))["model"] == FALLBACK
    assert fake.calls == [PRIMARY, FALLBACK]
    first, second = usage(job)
    assert (first["attempt_no"], first["outcome"], first["model"]) == (1, "UNKNOWN", PRIMARY)
    assert (first["input_price"], first["output_price"]) == (Decimal("0.8"), Decimal("2.7"))
    assert (second["attempt_no"], second["outcome"], second["model"]) == (2, "SUCCEEDED", FALLBACK)
    assert (second["input_price"], second["output_price"]) == (Decimal("0.4"), Decimal("2.4"))
    assert second["cost_yuan"] == cost(Decimal("0.4"), Decimal("2.4"))


def test_b_primary_invalid_result_then_fallback(s):
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: "outside", FALLBACK: "ok"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    assert row(job)["fallback_reason"] == "KB_RECOGNITION_RESULT_INVALID"
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "SUCCEEDED"
    assert [(u["attempt_no"], u["outcome"]) for u in usage(job)] == [(1, "SUCCEEDED"), (2, "SUCCEEDED")]


@pytest.mark.parametrize("second,final", [("outside", "INVALID_RESULT"), ("timeout", "UNKNOWN")])
def test_c_both_fail_final_and_never_a_third_call(s, second, final):
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: "timeout", FALLBACK: second})
    use(s, fake)
    assert worker.run_once(s.service) is True
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == final
    assert [worker.run_once(s.service) for _ in range(3)] == [False, False, False]
    assert fake.calls == [PRIMARY, FALLBACK]
    assert len(usage(job)) == 2


@pytest.mark.parametrize("outcome", ["NO_MATCH", "UNCLEAR"])
def test_d_primary_no_match_or_unclear_does_not_fall_back(s, outcome):
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: outcome, FALLBACK: "ok"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "SUCCEEDED" and row(job)["result"]["outcome"] == outcome
    assert fake.calls == [PRIMARY] and len(usage(job)) == 1


def test_e_empty_fallback_behaves_as_before(s):
    job, _ = create(s, fallback=None)
    assert row(job)["fallback_model"] is None
    fake = FakeProvider(**{PRIMARY: "timeout", FALLBACK: "ok"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "UNKNOWN" and len(usage(job)) == 1
    assert [worker.run_once(s.service) for _ in range(2)] == [False, False]
    assert fake.calls == [PRIMARY]
    # 变体：任务冻结了后备，但识别进程没有后备单价 → 同样终态、不换
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: "timeout", FALLBACK: "ok"})
    use(s, fake, settings(prices={PRIMARY: PRICES[PRIMARY]}))
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "UNKNOWN" and len(usage(job)) == 1
    assert worker.run_once(s.service) is False and fake.calls == [PRIMARY]
    # 变体：任务冻结了后备（API 侧缺行走了代码默认）、单价也有，但识别进程自己的后备留空 → 不换
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: "timeout", FALLBACK: "ok"})
    use(s, fake, settings(fallback=None))
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "UNKNOWN" and len(usage(job)) == 1
    assert worker.run_once(s.service) is False and fake.calls == [PRIMARY]


def test_g_primary_config_problem_goes_straight_to_fallback(s):
    job, _ = create(s, model="qwen3-vl-plus")
    fake = FakeProvider(**{FALLBACK: "ok"})
    use(s, fake)  # 识别进程的单价表没有 qwen3-vl-plus，但有后备
    assert worker.run_once(s.service) is True
    got = row(job)
    assert fake.calls == [] and got["state"] == "QUEUED" and usage(job) == []
    assert got["fallback_reason"] == "KB_RECOGNITION_PRICE_MISSING"
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "SUCCEEDED" and fake.calls == [FALLBACK]
    assert [(u["attempt_no"], u["model"]) for u in usage(job)] == [(2, FALLBACK)]
    # 变体：换到后备后发起人被撤权 → 发出前失败（主模型从没调过），一次都不调
    job, _ = create(s, model="qwen3-vl-plus")
    fake = FakeProvider(**{FALLBACK: "ok"})
    use(s, fake)
    assert worker.run_once(s.service) is True
    deny(s, "养殖员", "kb_recognition.create")
    assert worker.run_once(s.service) is True
    got = row(job)
    assert (got["state"], got["primary_called"]) == ("FAILED_BEFORE_ATTEMPT", False)
    assert fake.calls == [] and usage(job) == []


def _expire(job):
    with owner() as c:
        c.execute("UPDATE farm.kb_recognition_jobs SET lease_until=now()-interval '1 second' WHERE job_id=%s",
                  (job,))


def test_killed_on_primary_then_fallback_runs(s):
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: "kill", FALLBACK: "ok"})
    use(s, fake)
    with pytest.raises(SystemExit):
        worker.run_once(s.service)
    assert row(job)["state"] == "RUNNING" and row(job)["attempt_started_at"] is not None
    _expire(job)
    assert worker.run_once(s.service) is True  # 清扫补第 1 次用量 → 同一次领到后备并成功
    assert row(job)["state"] == "SUCCEEDED" and fake.calls == [PRIMARY, FALLBACK]
    assert [(u["attempt_no"], u["outcome"]) for u in usage(job)] == [(1, "UNKNOWN"), (2, "SUCCEEDED")]
    # 后备上同样被杀并过期 → 下一次：终态 UNKNOWN、补第 2 次 UNKNOWN 用量、没有可领的
    job, _ = create(s)
    fake = FakeProvider(**{PRIMARY: "kill", FALLBACK: "kill"})
    use(s, fake)
    with pytest.raises(SystemExit):
        worker.run_once(s.service)
    _expire(job)
    with pytest.raises(SystemExit):
        worker.run_once(s.service)
    _expire(job)
    assert worker.run_once(s.service) is False
    assert row(job)["state"] == "UNKNOWN" and fake.calls == [PRIMARY, FALLBACK]
    assert [(u["attempt_no"], u["outcome"]) for u in usage(job)] == [(1, "UNKNOWN"), (2, "UNKNOWN")]


def test_retry_creates_new_job_and_new_usage(s):
    s.service.kb_recognition_settings = settings(fallback=None)
    job, _ = create(s, fallback=None)
    use(s, FakeProvider(**{PRIMARY: "timeout"}))
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "UNKNOWN"
    again = data(s.farmer.post(s.path(f"/kb-recognition-jobs/{job}/retry"),
                               json={"client_job_id": str(uuid4())}), 201)
    assert again["job_id"] != job and row(again["job_id"])["retry_of"] == row(job)["job_id"]
    use(s, FakeProvider(**{PRIMARY: "ok"}))
    assert worker.run_once(s.service) is True
    assert row(again["job_id"])["state"] == "SUCCEEDED"
    assert len(usage(job)) + len(usage(again["job_id"])) == 2


def test_disabled_worker_claims_nothing(s):
    job, _ = create(s)
    use(s, None)
    assert worker.run_once(s.service) is False
    assert row(job)["state"] == "QUEUED" and row(job)["attempts"] == 0


@pytest.fixture
def recorder():
    rec = Recorder()
    meter.configure(rec)
    yield rec
    meter.configure(None)


def metered_provider(tmp_path, kind):
    """真实 provider + 计量包装的假 transport（同 farm_transport() 的包法，只是底下不联网）。"""
    key = tmp_path / "kb.key"
    key.write_text("placeholder-not-a-key\n")
    key.chmod(0o600)

    def transport(endpoint, token, body, timeout):
        return json.dumps({
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": reply(kind).content}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 200,
                      "prompt_tokens_details": {"image_tokens": 600}},
        }).encode()

    return KbRecognitionProvider(replace(settings(), key_file=key),
                                 transport=meter.metered_transport(transport, read_usage=farm_usage))


def test_kb_success_is_metered(s, recorder, tmp_path):
    job, _ = create(s)
    use(s, metered_provider(tmp_path, "ok"))
    assert worker.run_once(s.service) is True
    got = row(job)
    assert got["state"] == "SUCCEEDED"
    key = CallKey("IOT", "KB_RECOGNITION", str(job), 1, 1)
    [authorized] = recorder.authorize_calls
    assert authorized["key"] == key and authorized["model"] == PRIMARY
    assert authorized["tenant_id"] == str(got["organization_id"])
    assert authorized["object_ids"] == [str(got["unit_id"])]
    [report] = recorder.report_calls
    assert (report["key"], report["outcome"]) == (key, "SUCCEEDED")
    assert report["usage"] == meter.Usage(input_tokens=1000, image_tokens=600, output_tokens=200)


def test_kb_invalid_result_is_metered_as_rejected(s, recorder, tmp_path):
    job, _ = create(s, fallback=None)
    use(s, metered_provider(tmp_path, "outside"))
    assert worker.run_once(s.service) is True
    assert row(job)["state"] == "INVALID_RESULT"
    [report] = recorder.report_calls
    assert report["key"] == CallKey("IOT", "KB_RECOGNITION", str(job), 1, 1)
    assert report["outcome"] == "REJECTED"


def test_kb_denied_no_fallback(s, tmp_path):
    """被收费服务拒绝：标“已开始”之前就结束，不调模型、不换后备、不写用量。"""
    job, _ = create(s)  # 建时冻结了后备模型
    sent = []
    key = tmp_path / "kb.key"
    key.write_text("placeholder-not-a-key\n")
    key.chmod(0o600)

    def transport(*_):
        sent.append(1)
        raise AssertionError("被拒绝时不能调模型")

    use(s, KbRecognitionProvider(replace(settings(), key_file=key),
                                 transport=meter.metered_transport(transport, read_usage=farm_usage)))
    rec = Recorder(deny="NOT_ENTITLED")
    meter.configure(rec)
    try:
        assert worker.run_once(s.service) is True
    finally:
        meter.configure(None)
    got = row(job)
    assert (got["state"], got["error_code"]) == ("FAILED_BEFORE_ATTEMPT", "KB_RECOGNITION_AI_NOT_ENTITLED")
    assert got["attempt_no"] == 1 and got["attempt_started_at"] is None and got["fallback_reason"] is None
    assert sent == [] and rec.authorize_calls == [] and rec.report_calls == [] and usage(job) == []
    assert [(c["feature"], c["object_ids"]) for c in rec.check_calls] == [
        ("KB_RECOGNITION", [str(got["unit_id"])])]
    assert worker.run_once(s.service) is False  # 没有回排队给后备模型
    assert detail(s, job)["message"] == "还没开通 AI 会员"


class _CheckAllowsAuthorizeDenies(Recorder):
    """check 放行、authorize 拒绝（两次询问之间额度刚好用完 / 刚到期）。"""

    def authorize(self, key, *, tenant_id, object_ids, model):
        super().authorize(key, tenant_id=tenant_id, object_ids=object_ids, model=model)
        return Decision(False, "ENFORCE", "EXPIRED", True, tuple(object_ids))


def test_kb_denied_during_call_does_not_fall_back(s, tmp_path):
    """预查放行、调模型时才被拒：不调模型、不换后备，任务按原因码结束。"""
    job, _ = create(s)
    sent = []
    key = tmp_path / "kb.key"
    key.write_text("placeholder-not-a-key\n")
    key.chmod(0o600)
    use(s, KbRecognitionProvider(replace(settings(), key_file=key), transport=meter.metered_transport(
        lambda *_: sent.append(1), read_usage=farm_usage)))
    rec = _CheckAllowsAuthorizeDenies()
    meter.configure(rec)
    try:
        assert worker.run_once(s.service) is True
    finally:
        meter.configure(None)
    got = row(job)
    assert (got["state"], got["error_code"]) == ("UNKNOWN", "KB_RECOGNITION_AI_EXPIRED")
    assert got["attempt_no"] == 1 and got["fallback_reason"] is None
    assert sent == [] and rec.report_calls == []
    assert len(rec.check_calls) == 1 and len(rec.authorize_calls) == 1
    assert [u["outcome"] for u in usage(job)] == ["FAILED"]  # 本地用量行：没有 token、不计费
    assert worker.run_once(s.service) is False
