import hashlib
import io
import json
from contextlib import contextmanager
from uuid import uuid4

import pytest
from billing_fakes import Exploding, Recorder
from PIL import Image

from huahai_billing import meter
from huahai_billing.client import CallKey, Usage
from huahai_iot_farm import lab_dispatch_sender as sender
from huahai_iot_farm import lab_source
from huahai_iot_farm.billing_meter import farm_usage
from huahai_iot_farm.lab_document_provider import LabDocumentVisionProvider
from huahai_iot_farm.lab_source_handoff import HandoffUnavailable, SourceSnapshot


class Database:
    def __init__(self, grant):
        self.grants, self.attempts, self.receipts, self.events = [grant], {}, {}, []
        self.enabled = self.identity_allowed = self.lock_available = True
        self.fail_begin = False
        self.fail_finish = None
        self.preparations = {}
        self.order = {g["job_id"]: index for index, g in enumerate(self.grants)}

    @contextmanager
    def connect(self):
        database = self

        class Connection:
            autocommit = False

            def execute(self, query, params=()):
                if query == "SET TRANSACTION READ ONLY":
                    database.events.append("read-only")
                    self.result = None
                elif query == "SET synchronous_commit=on":
                    database.events.append("durable")
                elif "FROM pg_roles" in query:
                    self.result = {"allowed": database.identity_allowed, "rolsuper": False,
                                   "rolbypassrls": False, "rolcreaterole": False,
                                   "rolcreatedb": False, "rolreplication": False, "unsafe_membership": False,
                                   "unsafe_business": False}
                elif "FROM farm.lab_dispatch_pending()" in query:
                    self.result = [g for g in database.grants if database.enabled
                                   and g["source_sha256"] not in database.attempts]
                    self.result.sort(key=lambda g: database.order.get(g["job_id"], len(database.grants)))
                    self.result = self.result[:100]
                elif "lab_dispatch_preflight_wait" in query:
                    database.preparations[params[1]] = params[3]
                    database.order[params[1]] = len(database.grants) + len(database.preparations)
                    self.result = {"deferred": True}
                elif "pg_try_advisory_lock" in query:
                    database.events.append("lock")
                    self.result = {"locked": database.lock_available}
                elif "pg_advisory_unlock" in query:
                    database.events.append("unlock")
                elif "lab_dispatch_begin" in query:
                    assert self.autocommit is True
                    source = params[-2]
                    database.events.append("begin")
                    identity = None
                    if database.enabled and source not in database.attempts:
                        identity = uuid4()
                        database.attempts[source] = {"id": identity, "model": params[-3], "params": params}
                    self.result = {"attempt_id": identity}
                    if database.fail_begin:
                        raise ConnectionError("synthetic lost commit acknowledgement")
                elif "lab_dispatch_finish" in query:
                    assert self.autocommit is True
                    database.events.append("finish")
                    if database.fail_finish == "before":
                        raise ConnectionError("synthetic receipt not committed")
                    database.receipts[params[0]] = {"outcome": params[1], "response": params[2],
                                                   "result": params[3].obj if params[3] else None}
                    if database.fail_finish == "after":
                        raise ConnectionError("synthetic receipt acknowledgement lost")
                else:
                    pytest.fail("未预期的数据库操作：" + query)
                return self

            def fetchone(self):
                return self.result

            def fetchall(self):
                return self.result

            def close(self):
                database.events.append("close")

        yield Connection()


@pytest.fixture
def context(tmp_path):
    stream = io.BytesIO()
    Image.new("RGB", (24, 24), "white").save(stream, format="PNG")
    raw, asset_id = stream.getvalue(), uuid4()
    asset = {"asset_id": asset_id, "sha256": hashlib.sha256(raw).hexdigest(),
             "byte_size": len(raw), "content_type": "image/png"}
    (tmp_path / str(asset_id)).write_bytes(raw)
    seal = lab_source.materialize(tmp_path, {"asset": asset})
    evidence = lab_source.read_evidence(tmp_path, seal)
    source = SourceSnapshot(raw, json.dumps(evidence).encode())
    grant = {"organization_id": uuid4(), "job_id": uuid4(), "accepted_version": 1,
             "source_sha256": asset["sha256"], "evidence_sha256": seal.evidence_sha256,
             "guard_state": None}
    return Database(grant), source


def factory(*, transport, model="qwen3-vl-plus", key_loader=lambda _: "synthetic-test-key"):
    return LabDocumentVisionProvider(
        endpoint="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        allowed_origin="https://dashscope.aliyuncs.com", model=model, key_file="/not-a-real-key",
        approved=True, transport=transport, token_loader=key_loader,
    )


def response(body):
    content = json.loads(body)["messages"][0]["content"]
    view = next(item["text"].split("=", 1)[1] for item in content
                if item.get("text", "").startswith("view_ref="))
    output = {"views": [{"view_ref": view, "samples": [{
        "fields": [{"label": "样品编号", "raw": "S01", "quote": "样品编号：S01", "readable": True}],
        "results": [{"name": "合成项目", "result": "ND", "unit": "mg/kg", "method": None,
                     "lod": None, "loq": None, "analyte_form": None,
                     "quote": "合成项目 ND mg/kg", "readable": True}],
    }]}]}
    return json.dumps({"choices": [{"index": 0, "finish_reason": "stop", "message": {
        "role": "assistant", "content": json.dumps(output, ensure_ascii=False),
    }}]}).encode()


def run(database, source, **options):
    return sender.run_once(database.connect, source_socket="/not-used", publisher_uid=21001,
                           fetch_source=options.pop("fetch_source", lambda *_a, **_k: source),
                           provider_factory=options.pop("provider_factory", factory), **options)


def test_attempt_is_committed_before_transport_and_response_is_saved_separately(context):
    database, source = context

    def transport(endpoint, token, body, timeout):
        assert len(database.attempts) == 1 and not database.receipts
        assert database.events[-1] == "begin" and token == "synthetic-test-key"
        database.events.append("transport")
        return response(body)

    got = run(database, source, transport=transport)
    assert got["processed"] and got["state"] == "SUCCEEDED"
    receipt = database.receipts[got["attempt_id"]]
    row = receipt["result"]["candidates"][0]["fields"]["results"][0]
    assert row["qualifier"] == "NOT_DETECTED" and row["value"] is None
    assert receipt["response"]
    assert database.events[-5:] == ["begin", "transport", "finish", "unlock", "unlock"]
    assert database.events.index("durable") < database.events.index("begin")


@pytest.mark.parametrize("failure", ["timeout", "invalid"])
def test_unknown_or_unusable_response_never_repeats_source_across_document_and_model(context, failure):
    database, source = context
    calls = []

    def transport(*_):
        calls.append("sent")
        if failure == "timeout":
            raise TimeoutError("synthetic timeout")
        return b"incomplete provider response"

    got = run(database, source, transport=transport)
    assert got["state"] == ("UNKNOWN" if failure == "timeout" else "UNUSABLE")
    database.grants.append({**database.grants[0], "job_id": uuid4()})
    second = run(database, source, transport=transport,
                 provider_factory=lambda **kw: factory(model="qwen3.8-flash", **kw))
    assert second["state"] == "IDLE" and calls == ["sent"] and len(database.attempts) == 1


def test_company_closed_after_copy_does_not_start_and_reopen_uses_current_model(context):
    database, source = context

    def copy(*_a, **_k):
        database.enabled = False
        return source

    got = run(database, source, fetch_source=copy,
              transport=lambda *_: pytest.fail("公司已关闭，不得发送"))
    assert got["state"] == "WAITING" and not database.attempts
    database.enabled = True
    reopened = run(database, source, transport=lambda _e, _t, body, _timeout: response(body),
                   provider_factory=lambda **kw: factory(model="qwen3.8-flash", **kw))
    assert reopened["state"] == "SUCCEEDED"
    assert next(iter(database.attempts.values()))["model"] == "qwen3.8-flash"


@pytest.mark.parametrize("stage", ["begin", "finish-before", "finish-after"])
def test_uncertain_database_commit_is_not_an_automatic_model_retry(context, stage):
    database, source = context
    database.fail_begin = stage == "begin"
    database.fail_finish = stage.removeprefix("finish-") if stage.startswith("finish-") else None
    calls = []

    def transport(_e, _t, body, _timeout):
        calls.append("sent")
        return response(body)

    first = run(database, source, transport=transport)
    assert first["state"] == "UNAVAILABLE"
    assert run(database, source, transport=transport)["state"] == "IDLE"
    assert len(calls) == (0 if stage == "begin" else 1)
    assert len(database.attempts) == 1


@pytest.mark.parametrize("kind", ["key", "source", "disabled-model", "identity", "lock"])
def test_preflight_and_untrusted_identity_do_not_make_an_attempt_or_network_request(context, kind):
    database, source = context
    options = {"transport": lambda *_: pytest.fail("不能外发")}
    if kind == "key":
        options["provider_factory"] = lambda **kw: factory(key_loader=lambda _: "", **kw)
    elif kind == "source":
        def unavailable(*_a, **_k):
            raise HandoffUnavailable("合成的原件等待")
        options["fetch_source"] = unavailable
    elif kind == "disabled-model":
        options["provider_factory"] = lambda **_: None
    elif kind == "identity":
        database.identity_allowed = False
    else:
        database.lock_available = False
    result = run(database, source, **options)
    assert not result["processed"] and not database.attempts and not database.receipts


def test_default_off_company_does_not_read_source_or_model_key(context):
    database, source = context
    database.enabled = False
    got = run(database, source, provider_factory=lambda **_: pytest.fail("关闭公司不准备模型"),
              fetch_source=lambda *_a, **_k: pytest.fail("关闭公司不读原件"))
    assert got == {"processed": False, "state": "IDLE"}


def test_guarded_old_source_does_not_block_another_eligible_job(context):
    database, source = context
    database.grants.insert(0, {**database.grants[0], "source_sha256": "0" * 64,
                               "job_id": uuid4(), "guard_state": "UNKNOWN_STOP"})
    got = run(database, source, transport=lambda _e, _t, body, _timeout: response(body))
    assert got["state"] == "SUCCEEDED" and "0" * 64 not in database.attempts


def test_sender_cli_is_default_off_and_does_not_read_credentials(monkeypatch, capsys):
    from huahai_iot_farm import runtime

    monkeypatch.delenv("HUAI_FARM_LAB_DISPATCH_ENABLED", raising=False)
    monkeypatch.setattr(runtime, "protected_file", lambda *_a, **_k: pytest.fail("默认关闭不能读凭据"))
    assert sender.main() == 1
    assert "机构报告识别出口未启动" in capsys.readouterr().err


def test_one_hundred_preparation_failures_do_not_hide_the_next_valid_document(context):
    database, source = context
    valid = database.grants[0]
    bad = [{**valid, 'job_id': uuid4(), 'source_sha256': f'{number:064x}'} for number in range(100)]
    database.grants = [*bad, valid]
    database.order = {g['job_id']: index for index, g in enumerate(database.grants)}
    def fetch(_socket, grant, **_):
        if grant['job_id'] != valid['job_id']:
            raise HandoffUnavailable('合成准备失败，尚未发送')
        return source
    options = {'fetch_source': fetch, 'transport': lambda _e, _t, body, _s: response(body)}
    for _ in range(100):
        assert run(database, source, **options) == {'processed': False, 'state': 'WAITING'}
    assert not database.attempts and len(database.preparations) == 100
    assert run(database, source, **options)['state'] == 'SUCCEEDED'
    assert len(database.attempts) == 1


def metered(transport):
    return meter.metered_transport(transport, read_usage=farm_usage)


def with_usage(raw):
    return json.dumps({**json.loads(raw), "usage": {"prompt_tokens": 900, "completion_tokens": 120}}).encode()


def test_dispatch_is_metered(context):
    database, source = context
    recorder = Recorder()
    meter.configure(recorder)
    try:
        got = run(database, source, transport=metered(lambda _e, _t, body, _o: with_usage(response(body))))
    finally:
        meter.configure(None)
    assert got["state"] == "SUCCEEDED"
    key = CallKey("IOT", "LAB_DOCUMENT", str(got["attempt_id"]), 1, 1)
    organization = str(database.grants[0]["organization_id"])
    assert [(c["key"], c["tenant_id"]) for c in recorder.authorize_calls] == [(key, organization)]
    reports = [(c["key"], c["tenant_id"], c["model"], c["outcome"], c["usage"])
               for c in recorder.report_calls]
    assert reports == [
        (key, organization, "qwen3-vl-plus", "SUCCEEDED", Usage(input_tokens=900, output_tokens=120))]


@pytest.mark.parametrize(("failure", "outcome"), [("invalid", "REJECTED"), ("timeout", "UNKNOWN")])
def test_unusable_response_is_metered_as_rejected(context, failure, outcome):
    database, source = context

    def transport(*_):
        if failure == "timeout":
            raise TimeoutError("synthetic timeout")
        return b"incomplete provider response"

    recorder = Recorder()
    meter.configure(recorder)
    try:
        got = run(database, source, transport=metered(transport))
    finally:
        meter.configure(None)
    assert got["state"] == ("UNUSABLE" if failure == "invalid" else "UNKNOWN")
    attempt = next(iter(database.attempts.values()))["id"]
    assert [(r["key"], r["outcome"]) for r in recorder.report_calls] == [
        (CallKey("IOT", "LAB_DOCUMENT", str(attempt), 1, 1), outcome)]


def test_billing_failure_does_not_change_dispatch(context):
    database, source = context
    meter.configure(Exploding())
    try:
        got = run(database, source, transport=metered(lambda _e, _t, body, _o: response(body)))
    finally:
        meter.configure(None)
    assert got["state"] == "SUCCEEDED" and database.receipts[got["attempt_id"]]["response"]


def test_denied_dispatch_is_not_sent_and_settles_as_unusable(context):
    database, source = context
    calls = []

    def transport(_e, _t, body, _o):
        calls.append("sent")
        return response(body)

    recorder = Recorder(deny="EXPIRED")
    meter.configure(recorder)
    try:
        got = run(database, source, transport=metered(transport))
    finally:
        meter.configure(None)
    # 确定没发出：不当成“结果未知”，按不可用收尾（之后走现有的本地文字 + 核对原件）
    assert calls == [] and got["state"] == "UNUSABLE" and got["reason_code"] == "AI_EXPIRED"
    assert recorder.report_calls == []
    assert database.receipts[got["attempt_id"]] == {"outcome": "UNUSABLE", "response": None, "result": None}
