"""AI 分析报告生成任务的纯测试：假事务、假服务，不连数据库、不调模型。"""

import json
import re
import stat
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest.mock import ANY
from uuid import uuid4

import psycopg
import pytest
from billing_fakes import Exploding, Recorder

from huahai_billing import meter
from huahai_billing.client import CallKey
from huahai_iot_farm import ai_report_worker as worker
from huahai_iot_farm import quality_report_llm
from huahai_iot_farm.ai_report_periods import LOCAL
from huahai_iot_farm.ai_report_worker import ENGINE_VERSION, content_sha256, run_once, schedule
from huahai_iot_farm.billing_meter import farm_usage
from huahai_iot_farm.repository import FarmError

FIXTURE = Path(__file__).parent / "fixtures" / "ai_report_payload.json"
PAYLOAD = {k: v for k, v in json.loads(FIXTURE.read_text(encoding="utf-8")).items() if k != "ai"}
ACTOR, ORG = str(uuid4()), str(uuid4())
G, INSURER, S = str(uuid4()), str(uuid4()), str(uuid4())
U1, U2 = str(uuid4()), str(uuid4())
JOB = {
    "job_id": str(uuid4()), "lease_token": str(uuid4()), "report_id": str(uuid4()), "grant_id": G,
    "station_id": S, "kind": "MONTH", "index": 1, "period_start": "2026-11-17", "period_end": "2026-12-16",
    "insurer_no": "AIR-M01-20261117-ABC123", "company_no": "AIC-M01-20261117-DEF456",
    "data_cutoff_at": "2026-12-17T06:00:00+08:00", "attempts": 1, "reason": "SCHEDULED", "next_version": 1,
    "llm_attempted_at": None, "llm_input_sha256": None, "llm_result": None,
}


class Spy:
    """假模型：记调用次数，返回一句合格小结。"""

    def __init__(self):
        self.calls = 0

    def _chat(self, prompt, body):
        self.calls += 1
        first = next(c for c in body["candidates"] if c["kind"] == "summary")
        return {"summary": [first["id"]], "risks": []}, {"prompt_tokens": 11, "completion_tokens": 7}


class FakeTx:
    def __init__(self, service, read_only):
        self.service, self.read_only = service, read_only
        self.org, self.actor = ORG, ACTOR

    def one(self, sql, params=()):
        return self.service.call(self, sql, params)

    def insert(self, table, values):
        assert not self.read_only
        self.service.inserted.append((table, values))
        return values

    def execute(self, sql, params=()):
        assert not self.read_only
        self.service.executed.append((sql, params))


class FakeService:
    def __init__(self, *, grants=None, job=None, facts=None, provider=None, root=None, company_enabled=False,
                 finish_error=None, context_error=None, finish_version=None, renew=True):
        self.grants, self.job, self.facts = grants or [], job, facts
        self.ai_report_provider = provider
        self.private_storage_root = root
        self.company_enabled = company_enabled
        self.finish_error, self.context_error = finish_error, context_error
        self.finish_version, self.renew = finish_version, renew
        self.calls, self.enqueued, self.inserted, self.executed = [], [], [], []
        self.finished = None
        self.depth = 0  # 当前嵌套的事务层数（续租须在只读事务之外另开）
        self.repository = self

    @property
    def provider(self):
        return self.ai_report_provider

    def run(self, actor, org, callback, read_only=False):
        assert actor == ACTOR and org == ORG
        self.depth += 1
        try:
            return callback(FakeTx(self, read_only))
        finally:
            self.depth -= 1

    def call(self, tx, sql, params):
        name = re.search(r"farm\.(ai_report_\w+)\(", sql).group(1)
        self.calls.append(("farm." + name, *params))
        if name == "ai_report_grants":
            return {"value": self.grants}
        if name == "ai_report_enqueue":
            self.enqueued.append(params)
            return {"value": str(uuid4())}
        if name == "ai_report_claim":
            assert not tx.read_only
            job, self.job = self.job, None
            return {"value": job}
        if name == "ai_report_context":
            if self.context_error:
                raise self.context_error
            return {"value": {
                "station": {"station_id": S, "name": "示例基地", "time_zone": "Asia/Shanghai"},
                "insurer_name": "示例保险公司", "company_name": "示例养殖公司",
                "company_enabled": self.company_enabled, "categories": PAYLOAD["categories"],
                "units": [{"unit_id": U1, "name": "1 号塘", "code": "P1"},
                          {"unit_id": U2, "name": "2 号塘", "code": "P2"}],
                "weather_versions": [],
            }}
        if name == "ai_report_renew":
            assert not tx.read_only
            return {"value": self.renew}
        assert not tx.read_only, name
        if name == "ai_report_finish":
            if self.finish_error:
                raise self.finish_error
            self.finished = params[2].obj
            return {"value": self.finish_version or JOB["next_version"]}
        if name == "ai_report_fail" and self.renew is False:
            raise psycopg.errors.RaiseException("HUAI_REASON:REPORT_LEASE_CONFLICT")
        return {"value": None}

    def names(self):
        return [call[0] for call in self.calls]


@pytest.fixture(autouse=True)
def fake_extract(monkeypatch):
    """取数换成假的：照真实流程先读 context、续一次租，再给快照。"""

    def extract(tx, job, *, heartbeat=None, on_context=None):
        assert tx.read_only and on_context is not None
        context = tx.one("SELECT farm.ai_report_context(%s,%s) AS value", (job["job_id"], job["lease_token"]))
        on_context(context["value"])
        if heartbeat:
            assert tx.service.depth == 1  # 只读事务还开着
            heartbeat()
        return deepcopy(tx.service.facts)

    monkeypatch.setattr(worker.ai_report_facts, "extract", extract)


def test_schedule_enqueues_each_due_month_once():
    svc = FakeService(grants=[{"grant_id": G, "insurer_id": INSURER, "insured_from": "2026-11-17",
                               "insured_until": "2027-11-16", "station_ids": [S]}])
    now = datetime(2027, 1, 17, 6, 0, tzinfo=LOCAL)
    assert schedule(svc, ACTOR, ORG, now=now) == 2
    assert [(c[2], c[3]) for c in svc.enqueued] == [("MONTH", 1), ("MONTH", 2)]
    assert [(str(c[4]), str(c[5])) for c in svc.enqueued] == [
        ("2026-11-17", "2026-12-16"), ("2026-12-17", "2027-01-16")]


def test_schedule_skips_rejected_period_without_losing_others():
    svc = FakeService(grants=[{"grant_id": G, "insurer_id": INSURER, "insured_from": "2026-11-17",
                               "insured_until": "2027-11-16", "station_ids": [S]}])
    original = svc.call

    def call(tx, sql, params):
        if "ai_report_enqueue" in sql and params[3] == 1:
            raise psycopg.errors.RaiseException("HUAI_REASON:VALIDATION_FAILED")
        return original(tx, sql, params)

    svc.call = call
    transactions = []
    run = svc.run
    svc.run = lambda *a, **k: transactions.append(1) or run(*a, **k)
    assert schedule(svc, ACTOR, ORG, now=datetime(2027, 2, 17, 6, 0, tzinfo=LOCAL)) == 2
    assert [c[3] for c in svc.enqueued] == [2, 3]
    assert len(transactions) == 4  # 读授权一次 + 每期一个事务


def test_schedule_each_station_and_nothing_before_due():
    S2 = str(uuid4())
    svc = FakeService(grants=[{"grant_id": G, "insurer_id": INSURER, "insured_from": "2026-11-17",
                               "insured_until": "2027-11-16", "station_ids": [S, S2]}])
    assert schedule(svc, ACTOR, ORG, now=datetime(2026, 12, 17, 5, 59, tzinfo=LOCAL)) == 0
    assert schedule(svc, ACTOR, ORG, now=datetime(2026, 12, 17, 6, 0, tzinfo=LOCAL)) == 2
    assert [c[1] for c in svc.enqueued] == [S, S2]
    with pytest.raises(ValueError):
        schedule(svc, ACTOR, ORG, now=datetime(2026, 12, 17, 6, 0))


def test_no_job_returns_false():
    svc = FakeService()
    assert run_once(svc, ACTOR, ORG) is False
    assert svc.names() == ["farm.ai_report_claim"]


def test_no_readings_means_empty_and_no_model_call(tmp_path):
    svc = FakeService(job=JOB, facts=None, provider=Spy(), root=tmp_path)
    assert run_once(svc, ACTOR, ORG) is True
    assert svc.calls[-1][0] == "farm.ai_report_empty" and svc.provider.calls == 0
    assert list(tmp_path.iterdir()) == []
    assert "farm.ai_report_save_llm" not in svc.names()


def test_company_version_only_when_enabled_and_model_called_once(tmp_path):
    for enabled, files in ((False, 1), (True, 2)):
        root = tmp_path / str(enabled)
        root.mkdir(mode=0o700)
        svc = FakeService(job=JOB, facts=PAYLOAD, provider=Spy(), root=root, company_enabled=enabled)
        assert run_once(svc, ACTOR, ORG) is True
        assert len(list(root.iterdir())) == files and svc.provider.calls == 1
        assert (svc.finished["company_asset_id"] is not None) is enabled
        assert (svc.finished["company_pdf_sha256"] is not None) is enabled


def test_assets_registered_under_company_with_purpose_and_private_files(tmp_path):
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=None, root=tmp_path, company_enabled=True)
    run_once(svc, ACTOR, ORG)
    assets = {values["upload_purpose"]: values for table, values in svc.inserted if table == "media_assets"}
    assert set(assets) == {"AI_REPORT_INSURER", "AI_REPORT_COMPANY"}
    for purpose, key in (("AI_REPORT_INSURER", "insurer"), ("AI_REPORT_COMPANY", "company")):
        asset = assets[purpose]
        path = tmp_path / str(asset["asset_id"])
        assert asset["organization_id"] == ORG and asset["uploaded_by"] == ACTOR
        assert asset["object_key"] == str(asset["asset_id"]) and asset["upload_state"] == "VERIFIED"
        assert asset["content_type"] == "application/pdf" and asset["byte_size"] == path.stat().st_size
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert path.read_bytes().startswith(b"%PDF")
        assert svc.finished[key + "_asset_id"] == str(asset["asset_id"])
        assert svc.finished[key + "_pdf_sha256"] == asset["sha256"]
    assert svc.finished["unit_ids"] == [U1, U2]
    assert svc.finished["payload"]["categories"] == PAYLOAD["categories"]
    # 登记文件和写版本在同一个事务里，文件登记在前
    assert svc.names()[-1] == "farm.ai_report_finish" and not svc.executed


def test_provider_off_means_no_record_and_ai_off(tmp_path):
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=None, root=tmp_path)
    run_once(svc, ACTOR, ORG)
    assert "farm.ai_report_save_llm" not in svc.names()
    ai = svc.finished["payload"]["ai"]
    assert ai["state"] == "OFF" and ai["calls"] == 0 and svc.finished["llm_calls"] == 0
    # 开关关着也按优先级列出系统生成的结论
    assert ai["summary"] and {i["source"] for i in ai["summary"] + ai["risks"]} == {"SYSTEM"}


def test_attempt_is_recorded_before_call_then_result(tmp_path):
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=Spy(), root=tmp_path)
    run_once(svc, ACTOR, ORG)
    saves = [c for c in svc.calls if c[0] == "farm.ai_report_save_llm"]
    assert len(saves) == 2 and saves[0][4] is None and saves[1][4].obj["state"] == "READY"
    assert saves[0][3] == saves[1][3] and len(saves[0][3]) == 64
    assert svc.finished["llm_calls"] == 1 and svc.finished["llm_input_tokens"] == 11
    assert svc.finished["llm_output_tokens"] == 7


def test_unknown_previous_model_attempt_is_not_repeated(tmp_path):
    job = dict(JOB, llm_attempted_at="2026-12-17T06:00:05+08:00", llm_result=None)
    svc = FakeService(job=job, facts=PAYLOAD, provider=Spy(), root=tmp_path)
    run_once(svc, ACTOR, ORG)
    assert svc.provider.calls == 0 and svc.finished["payload"]["ai"]["state"] == "FAILED"
    assert "farm.ai_report_save_llm" not in svc.names()
    fallback = svc.finished["payload"]["ai"]["summary"]
    assert fallback and {i["source"] for i in fallback} == {"SYSTEM"}


def test_saved_result_for_same_input_is_reused(tmp_path):
    first = FakeService(job=JOB, facts=PAYLOAD, provider=Spy(), root=tmp_path / "a")
    run_once(first, ACTOR, ORG)
    saved = [c for c in first.calls if c[0] == "farm.ai_report_save_llm"][-1]
    job = dict(JOB, llm_attempted_at="2026-12-17T06:00:05+08:00", llm_input_sha256=saved[3],
               llm_result=saved[4].obj)
    again = FakeService(job=job, facts=PAYLOAD, provider=Spy(), root=tmp_path / "b")
    run_once(again, ACTOR, ORG)
    assert again.provider.calls == 0 and "farm.ai_report_save_llm" not in again.names()
    assert again.finished["payload"]["ai"] == first.finished["payload"]["ai"]
    assert again.finished["content_sha256"] == first.finished["content_sha256"]


def test_model_input_hash_changes_with_prompt_version_and_candidates(tmp_path, monkeypatch):
    def saved_hash(facts, folder):
        svc = FakeService(job=JOB, facts=facts, provider=Spy(), root=tmp_path / folder)
        run_once(svc, ACTOR, ORG)
        return [c for c in svc.calls if c[0] == "farm.ai_report_save_llm"][-1][3]

    first = saved_hash(PAYLOAD, "a")
    assert saved_hash(PAYLOAD, "b") == first
    changed = deepcopy(PAYLOAD)
    changed["alerts"]["handled"] = changed["alerts"]["total"] - 1  # 候选句变了
    assert saved_hash(changed, "c") != first
    monkeypatch.setattr(worker.ai_report_llm, "PROMPT_VERSION", "AI_REPORT_INTERPRETATION_X")
    assert saved_hash(PAYLOAD, "d") != first


def test_conclusion_error_gives_failed_ai_but_report_still_finishes(tmp_path, monkeypatch):
    def boom(payload):
        raise KeyError("坏数据")

    monkeypatch.setattr(worker.ai_report_llm, "conclusions", boom)
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=Spy(), root=tmp_path)
    run_once(svc, ACTOR, ORG)
    assert svc.provider.calls == 0 and "farm.ai_report_save_llm" not in svc.names()
    ai = svc.finished["payload"]["ai"]
    assert ai["state"] == "FAILED" and ai["summary"] == [] and ai["risks"] == []


def test_content_hash_covers_parties_engine_and_template():
    payload = {**PAYLOAD, "ai": {"state": "OFF"}}
    insurer = content_sha256(payload, ["INSURER"])
    assert insurer != content_sha256(payload, ["INSURER", "COMPANY"])
    assert content_sha256(payload, ["COMPANY", "INSURER"]) == content_sha256(payload, ["INSURER", "COMPANY"])
    assert ENGINE_VERSION == "ai-report-engine-v3"


def test_unchanged_content_keeps_old_version_and_drops_new_files(tmp_path):
    job = dict(JOB, next_version=3)
    svc = FakeService(job=job, facts=PAYLOAD, provider=None, root=tmp_path, company_enabled=True,
                      finish_version=2)
    assert run_once(svc, ACTOR, ORG) is True
    assert list(tmp_path.iterdir()) == []
    (sql, params), = svc.executed
    assert "upload_state='FAILED'" in sql and params[0] == ORG
    assert sorted(map(str, params[1])) == sorted(str(v["asset_id"]) for _, v in svc.inserted)
    assert "farm.ai_report_fail" not in svc.names()


def test_retryable_error_backs_off_and_cleans_files(tmp_path, monkeypatch):
    real = worker.ai_report_pdf.render

    def render(payload, path, **options):
        real(payload, path, **options)
        raise OSError("disk")  # 文件已写出一半后出错

    monkeypatch.setattr(worker.ai_report_pdf, "render", render)
    svc = FakeService(job=dict(JOB, attempts=1), facts=PAYLOAD, provider=None, root=tmp_path)
    run_once(svc, ACTOR, ORG)
    assert svc.calls[-1] == ("farm.ai_report_fail", JOB["job_id"], JOB["lease_token"], ANY, 30)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("error", [
    OSError("disk"),
    psycopg.OperationalError("连接在提交时断开"),
    psycopg.InterfaceError("连接已关闭"),
    FarmError("RETRYABLE_UNAVAILABLE", "数据服务暂时不可用", 503),
])
def test_unclear_finish_keeps_files_and_still_records_retry(tmp_path, caplog, error):
    svc = FakeService(job=dict(JOB, attempts=1), facts=PAYLOAD, provider=None, root=tmp_path,
                      company_enabled=True, finish_error=error)
    assert run_once(svc, ACTOR, ORG) is True
    kept = sorted(path.name for path in tmp_path.iterdir())
    assert len(kept) == 2 and all(name in caplog.text for name in kept)
    # 若其实已提交，任务已是 SUCCEEDED，fail 会因租约不符被库拒绝并被吞掉；没提交则按退避重试
    assert svc.calls[-1][0] == "farm.ai_report_fail"


def test_retry_delay_grows_and_stops_after_three_attempts(tmp_path):
    for attempts, delay in ((2, 60), (3, None)):
        svc = FakeService(job=dict(JOB, attempts=attempts), facts=PAYLOAD, provider=None, root=tmp_path,
                          finish_error=FarmError("RETRYABLE_UNAVAILABLE", "忙", 503))
        run_once(svc, ACTOR, ORG)
        assert svc.calls[-1][-1] == delay


def test_grant_no_longer_reportable_fails_without_retry(tmp_path):
    error = psycopg.errors.RaiseException("HUAI_REASON:RESOURCE_NOT_FOUND")
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=Spy(), root=tmp_path, context_error=error)
    assert run_once(svc, ACTOR, ORG) is True
    assert svc.calls[-1] == ("farm.ai_report_fail", JOB["job_id"], JOB["lease_token"], ANY, None)
    assert "不再生成" in svc.calls[-1][3] and svc.provider.calls == 0


def test_scope_changed_before_finish_fails_without_retry_and_cleans(tmp_path):
    error = psycopg.errors.RaiseException("HUAI_REASON:VALIDATION_FAILED")
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=None, root=tmp_path, finish_error=error,
                      company_enabled=True)
    run_once(svc, ACTOR, ORG)
    assert svc.calls[-1] == ("farm.ai_report_fail", JOB["job_id"], JOB["lease_token"], ANY, None)
    assert list(tmp_path.iterdir()) == []


def test_lost_lease_stops_quietly_without_fail(tmp_path):
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=Spy(), root=tmp_path, renew=False)
    assert run_once(svc, ACTOR, ORG) is True
    assert "farm.ai_report_fail" not in svc.names() and "farm.ai_report_finish" not in svc.names()
    assert svc.provider.calls == 0 and list(tmp_path.iterdir()) == []


def test_lease_conflict_from_finish_is_quiet_and_cleans(tmp_path):
    error = psycopg.errors.RaiseException("HUAI_REASON:REPORT_LEASE_CONFLICT")
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=None, root=tmp_path, finish_error=error)
    run_once(svc, ACTOR, ORG)
    assert "farm.ai_report_fail" not in svc.names() and list(tmp_path.iterdir()) == []


def test_raise_errors_reraises_after_recording(tmp_path):
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=None, root=tmp_path, finish_error=OSError("disk"))
    with pytest.raises(OSError):
        run_once(svc, ACTOR, ORG, raise_errors=True)
    assert svc.calls[-1][0] == "farm.ai_report_fail"


def test_heartbeat_uses_its_own_writable_transaction(tmp_path):
    svc = FakeService(job=JOB, facts=PAYLOAD, provider=None, root=tmp_path)
    run_once(svc, ACTOR, ORG)
    # 取数中途续一次（假取数里断言了此时只读事务仍开着），之后每步之间各续一次
    assert svc.names().count("farm.ai_report_renew") == 4


def metered_model(tmp_path, monkeypatch, sent):
    """真实百炼客户端 + 计量包装的假 transport：挑第一条 summary 候选句。"""
    monkeypatch.setattr(quality_report_llm, "protected_model_key", lambda path: "sk-test")

    def transport(endpoint, token, body, timeout):
        user = json.loads(json.loads(body)["messages"][1]["content"])
        first = next(c for c in user["candidates"] if c["kind"] == "summary")
        sent.append(first["id"])
        content = json.dumps({"summary": [first["id"]], "risks": []})
        return json.dumps({
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        }).encode()

    return quality_report_llm.BailianReportAnalysis(
        endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        allowed_origin="https://dashscope.aliyuncs.com", model="qwen3.8-flash",
        key_file=str(tmp_path / "key"), transport=meter.metered_transport(transport, read_usage=farm_usage),
    )


@pytest.mark.parametrize("client", [Recorder, Exploding])
def test_ai_report_metered_with_unit_ids(tmp_path, monkeypatch, client):
    billing = client()
    meter.configure(billing)
    try:
        sent = []
        svc = FakeService(job=dict(JOB, attempts=2), facts=PAYLOAD,
                          provider=metered_model(tmp_path / "k", monkeypatch, sent), root=tmp_path)
        assert run_once(svc, ACTOR, ORG) is True
    finally:
        meter.configure(None)
    # 计量（含计量故障）不改变报告结果
    assert len(sent) == 1 and svc.finished["payload"]["ai"]["state"] == "READY"
    if client is Exploding:
        return
    key = CallKey("IOT", "AI_REPORT_INSURER", JOB["job_id"], 2, 1)
    [authorized] = billing.authorize_calls
    assert authorized["key"] == key and authorized["tenant_id"] == ORG
    assert authorized["object_ids"] == [U1, U2]
    [report] = billing.report_calls
    assert (report["key"], report["outcome"]) == (key, "SUCCEEDED")
    assert report["usage"] == meter.Usage(input_tokens=11, output_tokens=7)
