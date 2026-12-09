from __future__ import annotations

import json
import threading

import pytest
from billing_fakes import Exploding, Recorder

from huahai_billing.client import CallKey, Usage
from huahai_billing.meter import (
    BillingDenied,
    billing_call,
    check,
    configure,
    configure_from_env,
    metered_transport,
    openai_usage,
)


@pytest.fixture(autouse=True)
def _reset_meter():
    yield
    configure(None)


def reply(prompt=100, completion=20, image=None):
    usage = {"prompt_tokens": prompt, "completion_tokens": completion}
    if image is not None:
        usage["prompt_tokens_details"] = {"image_tokens": image}
    return json.dumps({"choices": [], "usage": usage}).encode()


BODY = json.dumps({"model": "qwen3.8-flash"}).encode()


def test_success_reports_once_at_scope_exit():
    rec = Recorder()
    configure(rec)
    send = metered_transport(lambda *a, **k: reply(image=30))
    with billing_call("KB_RECOGNITION", tenant_id="o1", source_id="j1", attempt=2, object_ids=["u1"]):
        assert send("https://x", "tok", BODY, 60.0) == reply(image=30)
        assert rec.reports == []  # 退出前不报
    assert rec.authorized == [(CallKey("IOT", "KB_RECOGNITION", "j1", 2, 1), "o1", ["u1"], "qwen3.8-flash")]
    assert rec.reports == [
        (
            CallKey("IOT", "KB_RECOGNITION", "j1", 2, 1),
            "SUCCEEDED",
            Usage(input_tokens=100, image_tokens=30, output_tokens=20),
        )
    ]
    call = rec.report_calls[0]
    assert (call["tenant_id"], call["object_ids"], call["model"]) == ("o1", ["u1"], "qwen3.8-flash")
    assert call["occurred_at"] is not None


def test_scope_reject_and_exception_after_response_report_rejected():
    rec = Recorder()
    configure(rec)
    send = metered_transport(lambda *a, **k: reply())
    with billing_call("KOI_DAILY_SUMMARY", tenant_id="o1", source_id="s1") as call:
        send("https://x", "tok", BODY, 20.0)
        call.reject()
    with pytest.raises(ValueError), billing_call("POND_MAP", tenant_id="o1", source_id="s2"):
        send("https://x", "tok", BODY, 20.0)
        raise ValueError("bad result")
    assert [r[1] for r in rec.reports] == ["REJECTED", "REJECTED"]


def test_metered_transport_never_blocks_model_call():
    configure(Exploding())  # authorize / report 都抛异常
    send = metered_transport(lambda *a, **k: reply())
    with billing_call("KB_RECOGNITION", tenant_id="o1", source_id="j1"):
        assert send("https://x", "tok", BODY, 60.0) == reply()
    assert check("KB_RECOGNITION", tenant_id="o1").allowed is True


def test_transport_error_classification():
    class ProviderError(Exception):
        def __init__(self, code):
            super().__init__(code)
            self.code = code

    rec = Recorder()
    configure(rec)
    auth_error = ProviderError("POND_MAP_PROVIDER_AUTH_FAILED")

    def failing(*a, **k):
        raise auth_error

    def timing_out(*a, **k):
        raise TimeoutError("slow")

    with billing_call("POND_MAP", tenant_id=None, source_id="j1"):
        with pytest.raises(ProviderError) as caught:
            metered_transport(failing)("https://x", "tok", BODY, 20.0)
        assert caught.value is auth_error
        assert [r[1] for r in rec.reports] == ["FAILED"]  # 立即报
        with pytest.raises(TimeoutError):
            metered_transport(timing_out)("https://x", "tok", BODY, 20.0)
    assert [(r[0].seq, r[1], r[2]) for r in rec.reports] == [(1, "FAILED", Usage()), (2, "UNKNOWN", Usage())]


def test_two_calls_in_one_scope_get_seq_1_and_2():
    rec = Recorder()
    configure(rec)
    send = metered_transport(lambda *a, **k: reply())
    with billing_call("QUALITY_REPORT_AI", tenant_id="o1", source_id="j9", attempt=3):
        send("https://x", "tok", BODY, 20.0)
        send("https://x", "tok", b"not json", 20.0)
    assert [r[0] for r in rec.reports] == [
        CallKey("IOT", "QUALITY_REPORT_AI", "j9", 3, 1),
        CallKey("IOT", "QUALITY_REPORT_AI", "j9", 3, 2),
    ]
    assert [a[3] for a in rec.authorized] == ["qwen3.8-flash", "unknown"]


def test_unscoped_or_unconfigured_passes_through():
    rec = Recorder()
    send = metered_transport(lambda *a, **k: reply())
    with billing_call("KB_RECOGNITION", tenant_id="o1", source_id="j1"):
        assert send("https://x", "tok", BODY, 60.0) == reply()
    configure(rec)
    assert send("https://x", "tok", BODY, 60.0) == reply()
    assert rec.authorized == [] and rec.reports == []


def test_kwargs_pass_through():
    rec = Recorder()
    configure(rec)
    seen = {}
    sink = object()

    def transport(endpoint, token, body, timeout, **kwargs):
        seen.update(endpoint=endpoint, token=token, body=body, timeout=timeout, **kwargs)
        return reply()

    with billing_call("POND_MAP", tenant_id=None, source_id="j1"):
        metered_transport(transport)("https://x", "tok", BODY, 20.0, response_sink=sink)
    assert seen == {
        "endpoint": "https://x",
        "token": "tok",
        "body": BODY,
        "timeout": 20.0,
        "response_sink": sink,
    }


def test_custom_read_usage_is_used():
    rec = Recorder()
    configure(rec)
    send = metered_transport(lambda *a, **k: b"stream", read_usage=lambda raw: Usage(output_tokens=len(raw)))
    with billing_call("POND_MAP", tenant_id=None, source_id="j1"):
        send("https://x", "tok", BODY, 20.0)
    assert rec.reports[0][2] == Usage(output_tokens=6)


def test_begin_finish_for_non_http_model():
    rec = Recorder()
    configure(rec)
    with billing_call("KOI_SCORING", tenant_id="o1", source_id="sc1", object_ids=["p1"]) as call:
        call.finish("SUCCEEDED", Usage(calls=1))  # 没 begin 就 finish：不报
        decision = call.begin("koi-rank-1")
        assert decision.allowed
        call.finish("SUCCEEDED", Usage(calls=1, seconds=12.0))
        call.finish("SUCCEEDED", Usage(calls=1, seconds=12.0))  # 重复 finish：不报
    with billing_call("KOI_SCORING", tenant_id="o1", source_id="sc2") as call:
        call.begin("koi-rank-1")
    assert rec.authorized[0] == (CallKey("IOT", "KOI_SCORING", "sc1", 1, 1), "o1", ["p1"], "koi-rank-1")
    assert rec.reports == [
        (CallKey("IOT", "KOI_SCORING", "sc1", 1, 1), "SUCCEEDED", Usage(calls=1, seconds=12.0)),
        (CallKey("IOT", "KOI_SCORING", "sc2", 1, 1), "UNKNOWN", Usage()),
    ]
    assert rec.report_calls[0]["model"] == "koi-rank-1"


def test_scopes_are_isolated_between_threads():
    rec = Recorder()
    configure(rec)
    barrier = threading.Barrier(2)

    def transport(*a, **k):
        barrier.wait(timeout=5)  # 两个线程的作用域同时处于打开状态
        return reply()

    send = metered_transport(transport)
    errors = []

    def worker(source_id):
        try:
            with billing_call("KB_RECOGNITION", tenant_id=source_id, source_id=source_id):
                send("https://x", "tok", BODY, 60.0)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert errors == []
    assert sorted((c["key"].source_id, c["key"].seq, c["tenant_id"]) for c in rec.report_calls) == [
        ("a", 1, "a"),
        ("b", 1, "b"),
    ]


def test_openai_usage_tolerates_garbage():
    assert openai_usage(b"not json") is None
    assert openai_usage(b"[1, 2]") is None
    assert openai_usage(json.dumps({"choices": []}).encode()) is None
    assert openai_usage(json.dumps({"usage": "x"}).encode()) is None
    assert openai_usage(reply(prompt=-1, completion="20")) == Usage()
    assert openai_usage(
        json.dumps({"usage": {"prompt_tokens": True, "completion_tokens": 5}}).encode()
    ) == Usage(output_tokens=5)
    assert openai_usage(reply(image=-3)) == Usage(input_tokens=100, output_tokens=20)
    assert openai_usage(reply(image=7)) == Usage(input_tokens=100, image_tokens=7, output_tokens=20)


def test_configure_from_env_bad_config_disables_without_raising(caplog):
    assert configure_from_env({}) is False
    assert configure_from_env({"HUAI_BILLING_URL": "http://10.0.0.1:8096"}) is False
    assert "billing disabled" in caplog.text


def test_scope_exit_in_another_context_still_reports_and_keeps_business_result(caplog):
    import contextvars
    import logging

    rec = Recorder()
    configure(rec)
    send = metered_transport(lambda *a, **k: reply())
    scope = billing_call("KB_RECOGNITION", tenant_id="o1", source_id="ctx")
    context = contextvars.copy_context()

    def enter_and_call():
        scope.__enter__()
        return send("https://x", "tok", BODY, 60.0)

    assert context.run(enter_and_call) == reply()
    # 在另一个上下文退出：ContextVar.reset 会失败，但收尾照样跑、不向业务抛异常
    with caplog.at_level(logging.ERROR):
        assert scope.__exit__(None, None, None) is False
    assert "billing scope reset failed" in caplog.text
    assert [r[1] for r in rec.reports] == ["SUCCEEDED"]


def test_denied_call_never_reaches_the_model():
    rec = Recorder(deny="NOT_ENTITLED")
    configure(rec)
    calls = []

    def transport(*a, **k):
        calls.append(a)
        return reply()

    send = metered_transport(transport)
    with (
        pytest.raises(BillingDenied) as info,
        billing_call("KB_RECOGNITION", tenant_id="o1", source_id="j1", object_ids=["u1"]),
    ):
        send("https://x", "tok", BODY, 60.0)
    assert info.value.reason == "NOT_ENTITLED"
    assert info.value.denied_objects == ("u1",)
    assert calls == [] and rec.reports == []
    assert check("KB_RECOGNITION", tenant_id="o1", object_ids=["u1"]).allowed is False
    configure(None)
    assert check("KB_RECOGNITION", tenant_id="o1").allowed is True


def test_denied_begin_reports_nothing():
    rec = Recorder(deny="QUOTA_EXHAUSTED")
    configure(rec)
    with billing_call("KOI_SCORING", tenant_id="o1", source_id="sc1") as call:
        decision = call.begin("koi-rank-1")
        assert decision.allowed is False and decision.reason == "QUOTA_EXHAUSTED"
        call.finish("REJECTED", Usage())  # 被拒后 finish 也不报
    assert len(rec.authorize_calls) == 1 and rec.reports == []
