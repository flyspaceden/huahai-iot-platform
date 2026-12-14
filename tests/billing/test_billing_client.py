from __future__ import annotations

import io
import json
import logging
import os
import threading
import time
import urllib.error
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from huahai_billing.client import (
    BillingClient,
    BillingError,
    CallKey,
    Decision,
    Usage,
    client_from_env,
)

URL = "http://127.0.0.1:8096"
TOKEN = "t" * 40
KEY = CallKey("IOT", "KB_RECOGNITION", "job-1", 1, 1)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Response(io.BytesIO):
    def __init__(self, status, payload):
        super().__init__(json.dumps(payload).encode())
        self.status = status


class Switchable:
    """假收费服务：up=False 时像连不上；statuses 可按路径预设回应码队列。"""

    def __init__(self, up=True):
        self.up = up
        self.calls = 0
        self.statuses: dict[str, list[int]] = {}
        self.requests: list[tuple[str, str, dict, dict | None]] = []
        self._lock = threading.Lock()

    def open(self, request, *, timeout):
        with self._lock:
            self.calls += 1
            if not self.up:
                raise urllib.error.URLError("connection refused")
            parts = urlsplit(request.full_url)
            body = json.loads(request.data) if request.data else None
            self.requests.append((request.get_method(), parts.path, dict(request.header_items()), body))
            queue = self.statuses.get(parts.path)
            status = queue.pop(0) if queue else 200
        if status >= 300:
            raise urllib.error.HTTPError(
                request.full_url,
                status,
                "err",
                {},
                io.BytesIO(json.dumps({"error": {"code": "X_CODE"}}).encode()),
            )
        if parts.path == "/v1/authorize":
            return Response(200, {"allowed": True, "mode": "METER_ONLY", "reason": None})
        if parts.path == "/v1/usage":
            return Response(200, {"recorded": True, "cost_yuan": None, "priced": False})
        return Response(status, {"items": []})

    def bodies(self, path):
        return [body for _method, p, _headers, body in self.requests if p == path]


def Down():
    return Switchable(up=False)


def report(client, key=KEY):
    return client.report(
        key,
        tenant_id="o1",
        object_ids=["u1"],
        model="m",
        outcome="SUCCEEDED",
        usage=Usage(input_tokens=10, output_tokens=2),
    )


def test_authorize_fails_open_when_unreachable(tmp_path):
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Down())
    assert c.authorize(KEY, tenant_id="o1", object_ids=[], model="m") == Decision(
        True, "UNREACHABLE", None, False
    )


def test_authorize_returns_service_decision_when_up(tmp_path):
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Switchable())
    assert c.authorize(KEY, tenant_id=None, object_ids=["u1"], model="m") == Decision(
        True, "METER_ONLY", None, True
    )


def test_report_spools_when_down_and_flush_replays_once(tmp_path):
    opener = Switchable(up=False)
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=FakeClock())
    assert (
        c.report(
            KEY,
            tenant_id="o1",
            object_ids=["u1"],
            model="m",
            outcome="SUCCEEDED",
            usage=Usage(input_tokens=10, output_tokens=2),
        )
        is False
    )
    assert len(list(tmp_path.glob("*.json"))) == 1
    opener.up = True
    c._clock.advance(31)
    assert c.flush() == 1 and c.flush() == 0
    assert list(tmp_path.glob("*.json")) == []
    sent = opener.bodies("/v1/usage")
    assert len(sent) == 1 and sent[0]["input_tokens"] == 10 and sent[0]["occurred_at"]
    assert sent[0]["source_id"] == "job-1" and sent[0]["object_ids"] == ["u1"]


def test_report_sends_directly_when_up(tmp_path):
    opener = Switchable()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=FakeClock())
    assert report(c) is True
    assert list(tmp_path.glob("*.json")) == []
    assert len(opener.bodies("/v1/usage")) == 1


def test_circuit_breaker_skips_network_for_30_seconds(tmp_path):
    opener = Down()
    clock = FakeClock()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=clock)
    c.authorize(KEY, tenant_id="o1", object_ids=[], model="m")
    assert opener.calls == 1
    clock.advance(29)
    assert c.authorize(KEY, tenant_id="o1", object_ids=[], model="m").reachable is False
    assert report(c) is False
    assert opener.calls == 1
    assert len(list(tmp_path.glob("*.json"))) == 1
    clock.advance(2)
    c.authorize(KEY, tenant_id="o1", object_ids=[], model="m")
    assert opener.calls == 2


def test_flush_moves_422_to_rejected_and_stops_on_other_failure(tmp_path):
    opener = Switchable(up=False)
    clock = FakeClock()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=clock)
    for i in range(3):
        report(c, CallKey("IOT", "KB_RECOGNITION", f"job-{i}", 1, 1))
    assert len(list(tmp_path.glob("*.json"))) == 3
    opener.up = True
    clock.advance(31)
    opener.statuses["/v1/usage"] = [422, 503]
    assert c.flush() == 0
    assert len(list((tmp_path / "rejected").glob("*.json"))) == 1
    assert len(list(tmp_path.glob("*.json"))) == 2
    assert list(tmp_path.glob("*.sending")) == []
    assert len(opener.bodies("/v1/usage")) == 2  # 第二个失败后停止，第三个没发
    assert c.flush() == 2
    assert list(tmp_path.glob("*.json")) == []


def test_no_spool_dir_logs_and_returns_false(caplog):
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=None, opener=Down())
    with caplog.at_level(logging.ERROR):
        assert report(c) is False
    assert "job-1" in caplog.text
    assert TOKEN not in caplog.text


def test_report_and_authorize_never_raise(tmp_path):
    class Broken:
        def open(self, request, *, timeout):
            raise RuntimeError("boom")

    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Broken())
    assert c.authorize(KEY, tenant_id="o1", object_ids=[], model="m").allowed is True
    assert report(c) is False
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_two_threads_spooling_and_flushing_send_each_record_once(tmp_path):
    opener = Switchable(up=False)
    clock = FakeClock()
    clients = [
        BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=clock)
        for _ in range(2)
    ]

    def spool(index):
        for i in range(50):
            report(clients[index], CallKey("IOT", "KB_RECOGNITION", f"job-{index}-{i}", 1, 1))

    threads = [threading.Thread(target=spool, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(list(tmp_path.glob("*.json"))) == 100

    opener.up = True
    clock.advance(31)
    results = [0, 0]
    barrier = threading.Barrier(2)

    def flush(index):
        barrier.wait()
        results[index] = clients[index].flush(100)

    threads = [threading.Thread(target=flush, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    source_ids = [body["source_id"] for body in opener.bodies("/v1/usage")]
    assert len(source_ids) == 100 and len(set(source_ids)) == 100
    assert sum(results) == 100
    assert list(tmp_path.glob("*.json")) == [] and list(tmp_path.glob("*.sending")) == []


def test_authorization_header_and_no_proxy(tmp_path, monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, self.headers["Authorization"]))
            data = json.dumps({"allowed": True, "mode": "METER_ONLY", "reason": None}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        c = BillingClient(
            base_url=f"http://127.0.0.1:{server.server_address[1]}", token=TOKEN, spool_dir=tmp_path
        )
        assert c.authorize(KEY, tenant_id="o1", object_ids=[], model="m").reachable is True
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [("/v1/authorize", f"Bearer {TOKEN}")]


def test_admin_raises_billing_error_with_code(tmp_path):
    opener = Switchable()
    c = BillingClient(base_url=URL, token=TOKEN, opener=opener)
    assert c.admin("GET", "/v1/admin/models", query={"a": "1"}) == {"items": []}
    opener.statuses["/v1/admin/models"] = [403]
    with pytest.raises(BillingError) as caught:
        c.admin("GET", "/v1/admin/models")
    assert (caught.value.status, caught.value.code) == (403, "X_CODE")
    opener.up = False
    with pytest.raises(BillingError) as caught:
        c.admin("PUT", "/v1/admin/models/m", body={"actor": "x"})
    assert (caught.value.status, caught.value.code) == (503, "BILLING_UNAVAILABLE")


def test_client_from_env(tmp_path):
    assert client_from_env({}) is None
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n")
    token_file.chmod(0o600)
    with pytest.raises(ValueError):
        client_from_env(
            {"HUAI_BILLING_URL": "http://10.0.0.1:8096", "HUAI_BILLING_TOKEN_FILE": str(token_file)}
        )
    with pytest.raises(ValueError):
        client_from_env({"HUAI_BILLING_URL": URL, "HUAI_BILLING_TOKEN_FILE": str(tmp_path / "missing")})
    with pytest.raises(ValueError):
        client_from_env(
            {
                "HUAI_BILLING_URL": URL,
                "HUAI_BILLING_TOKEN_FILE": str(token_file),
                "HUAI_BILLING_SPOOL_DIR": "relative/spool",
            }
        )
    client = client_from_env(
        {"X_URL": URL, "X_TOKEN_FILE": str(token_file), "X_SPOOL_DIR": str(tmp_path / "spool")}, prefix="X"
    )
    assert isinstance(client, BillingClient)


def test_freshly_claimed_old_record_is_not_reclaimed_by_startup_recovery(tmp_path):
    clock = FakeClock()
    opener = Switchable(up=False)
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=clock)
    report(c)
    (spooled,) = tmp_path.glob("*.json")
    old = time.time() - 3600
    os.utime(spooled, (old, old))
    seen_during_send = []

    class StartsAnotherProcess(Switchable):
        def open(self, request, *, timeout):
            # 另一个进程恰在发送途中启动：不能把刚抢到的记录当遗留件收回。
            BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Down())
            seen_during_send.append(sorted(p.suffix for p in tmp_path.iterdir() if p.is_file()))
            return super().open(request, timeout=timeout)

    c._opener = sender = StartsAnotherProcess()
    clock.advance(31)
    assert c.flush() == 1
    assert seen_during_send == [[".sending"]]
    assert len(sender.bodies("/v1/usage")) == 1
    assert [p for p in tmp_path.iterdir() if p.is_file()] == []


def test_auto_flush_runs_off_the_callers_thread(tmp_path):
    clock = FakeClock()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Down(), clock=clock)
    report(c)
    release = threading.Event()
    usage_threads = []

    class SlowUsage(Switchable):
        def open(self, request, *, timeout):
            if request.full_url.endswith("/v1/usage"):
                usage_threads.append(threading.get_ident())
                release.wait(5)
            return super().open(request, timeout=timeout)

    c._opener = opener = SlowUsage()
    clock.advance(31)
    assert c.authorize(KEY, tenant_id="o1", object_ids=[], model="m").reachable is True
    assert not release.is_set()  # authorize 已返回，补报仍卡在后台
    release.set()
    deadline = time.monotonic() + 5
    while list(tmp_path.glob("*.json")) or list(tmp_path.glob("*.sending")):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert usage_threads and threading.get_ident() not in usage_threads
    assert len(opener.bodies("/v1/usage")) == 1


def test_unexpected_send_error_during_flush_restores_record(tmp_path):
    clock = FakeClock()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Down(), clock=clock)
    report(c)

    class Broken:
        def open(self, request, *, timeout):
            raise RuntimeError("boom")

    c._opener = Broken()
    clock.advance(31)
    assert c.flush() == 0
    assert len(list(tmp_path.glob("*.json"))) == 1 and list(tmp_path.glob("*.sending")) == []


def test_non_string_ids_are_sent_as_strings(tmp_path):
    opener = Switchable()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=FakeClock())
    tenant, unit = uuid.uuid4(), uuid.uuid4()
    assert (
        c.report(
            KEY, tenant_id=tenant, object_ids=[unit], model="m", outcome="SUCCEEDED", usage=Usage(calls=1)
        )
        is True
    )
    (body,) = opener.bodies("/v1/usage")
    assert body["tenant_id"] == str(tenant) and body["object_ids"] == [str(unit)]


def test_client_from_env_rejects_fifo_and_non_ascii_token(tmp_path):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(ValueError):
        client_from_env({"HUAI_BILLING_URL": URL, "HUAI_BILLING_TOKEN_FILE": str(fifo)})
    token_file = tmp_path / "token"
    token_file.write_text("令" * 40)
    token_file.chmod(0o600)
    with pytest.raises(ValueError):
        client_from_env({"HUAI_BILLING_URL": URL, "HUAI_BILLING_TOKEN_FILE": str(token_file)})


def test_object_ids_are_deduped_and_capped_at_200_with_one_warning(tmp_path, caplog, monkeypatch):
    from huahai_billing import client as client_module

    monkeypatch.setattr(client_module, "_object_ids_warned", threading.Event())
    opener = Switchable()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener, clock=FakeClock())
    ids = ["dup", *[f"u{i}" for i in range(250)], "dup"]
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            c.authorize(KEY, tenant_id="o1", object_ids=ids, model="m")
            c.report(
                KEY, tenant_id="o1", object_ids=ids, model="m", outcome="SUCCEEDED", usage=Usage(calls=1)
            )
    expected = ["dup", *[f"u{i}" for i in range(199)]]
    assert [body["object_ids"] for body in opener.bodies("/v1/authorize")] == [expected, expected]
    assert [body["object_ids"] for body in opener.bodies("/v1/usage")] == [expected, expected]
    assert caplog.text.count("object_ids truncated") == 1


def test_flush_recovers_stale_sending_left_by_a_crashed_process(tmp_path):
    clock = FakeClock()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Down(), clock=clock)
    report(c)
    (spooled,) = tmp_path.glob("*.json")
    # 另一个进程抢占后崩溃：留下 .sending。刚留下的不收回，超过 300 秒的才收回。
    sending = spooled.with_suffix(".sending")
    os.replace(spooled, sending)
    c._opener = opener = Switchable()
    clock.advance(31)
    assert c.flush() == 0
    assert list(tmp_path.glob("*.sending")) == [sending]
    old = time.time() - 301
    os.utime(sending, (old, old))
    assert c.flush() == 1
    assert len(opener.bodies("/v1/usage")) == 1
    assert [p for p in tmp_path.iterdir() if p.is_file()] == []


class Answering(Switchable):
    """按路径固定回应 JSON 的假收费服务。"""

    def __init__(self, answers):
        super().__init__()
        self.answers = answers
        self.timeouts: list[float] = []

    def open(self, request, *, timeout):
        self.timeouts.append(timeout)
        path = urlsplit(request.full_url).path
        if path in self.answers:
            with self._lock:
                body = json.loads(request.data) if request.data else None
                self.requests.append((request.get_method(), path, dict(request.header_items()), body))
            return Response(200, self.answers[path])
        return super().open(request, timeout=timeout)


DENY = {"allowed": False, "mode": "ENFORCE", "reason": "QUOTA_EXHAUSTED", "denied_objects": []}


def test_authorize_and_check_understand_denied(tmp_path):
    opener = Answering(
        {
            "/v1/authorize": DENY,
            "/v1/check": {
                "allowed": True,
                "mode": "OBSERVE",
                "reason": None,
                "denied_objects": ["u2"],
                "would_deny": "NOT_ENTITLED",
            },
        }
    )
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener)
    decision = c.authorize(KEY, tenant_id="o1", object_ids=["u1"], model="m")
    assert decision.allowed is False
    assert decision == Decision(False, "ENFORCE", "QUOTA_EXHAUSTED", True, ())
    checked = c.check(feature="KB_RECOGNITION", tenant_id="o1", object_ids=["u2"], timeout=0.5)
    assert checked == Decision(True, "OBSERVE", None, True, ("u2",))
    assert opener.bodies("/v1/check") == [
        {"system": "IOT", "feature": "KB_RECOGNITION", "tenant_id": "o1", "object_ids": ["u2"]}
    ]
    assert opener.timeouts[-1] == 0.5


def test_check_and_quota_fail_open(tmp_path):
    clock = FakeClock()
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=Down(), clock=clock)
    decision = c.check(feature="KB_RECOGNITION", tenant_id="o1", object_ids=[])
    assert decision.allowed is True and decision.reachable is False
    assert c.quota("o1") is None
    # 形状不对也放行
    c._opener = Answering({"/v1/check": {"allowed": "no"}, "/v1/tenants/o1/quota": ["x"]})
    clock.advance(31)
    assert c.check(feature="F", tenant_id="o1", object_ids=[]).reachable is False
    assert c.quota("o1") is None


def test_quota_returns_service_object(tmp_path):
    quota = {"mode": "ENFORCE", "status": "ACTIVE", "percent": 40, "entitled_object_ids": ["u1"]}
    opener = Answering({"/v1/tenants/o1/quota": quota})
    c = BillingClient(base_url=URL, token=TOKEN, spool_dir=tmp_path, opener=opener)
    assert c.quota("o1") == quota
    assert opener.requests[-1][0] == "GET"
