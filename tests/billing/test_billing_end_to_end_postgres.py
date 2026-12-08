"""第一期整条链路：真库 + 真收费服务进程 + 真客户端 + 假百炼。

前提：本地专用测试库（scripts/dev/live_test_db.sh up，写好 .local/farm-dev/owner-dsn）。
模块夹具以属主身份应用 110、登记一个 METER 和一个 ADMIN 调用方（令牌写进 0600 文件），
再把收费服务（store 以 SET ROLE huahai_billing_service 连接）起在 127.0.0.1 的空闲端口上。
用量表只追加，所以每个用例的公司编号、来源编号都带随机后缀，互不干扰。"""

import hashlib
import json
import os
import secrets
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg
import pytest
import uvicorn
from billing_pg import MIGRATION, ROOT

from huahai_billing.app import create_billing_app
from huahai_billing.client import BillingClient
from huahai_billing.files import read_token
from huahai_billing.meter import billing_call, configure, metered_transport
from huahai_billing.store import PostgresBillingStore

OWNER_DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
BEIJING = timezone(timedelta(hours=8))
MODEL = "qwen3.8-flash"
# 迁移 110 给 qwen3.8-flash 的初始单价（元 / 百万 token）
INPUT_PRICE, OUTPUT_PRICE = Decimal("0.8"), Decimal("2.7")


def _owner_dsn() -> str:
    return OWNER_DSN_FILE.read_text().strip()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _write_token(directory, name: str, token: str) -> str:
    path = directory / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(token)
    return str(path)


def _service_connection() -> psycopg.Connection:
    connection = psycopg.connect(_owner_dsn(), autocommit=False, connect_timeout=3)
    connection.execute("SET ROLE huahai_billing_service")
    connection.commit()
    return connection


@pytest.fixture(scope="module")
def billing_service(tmp_path_factory):
    if not OWNER_DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    secrets_dir = tmp_path_factory.mktemp("billing-tokens")
    files = {}
    with psycopg.connect(_owner_dsn(), autocommit=True) as connection:
        assert connection.info.dbname == "huahai_farm_local_20261015"
        assert connection.info.host == "127.0.0.1"
        connection.execute((ROOT / MIGRATION).read_text())
        suffix = secrets.token_hex(4)
        for scope in ("METER", "ADMIN"):
            token = secrets.token_hex(32)
            connection.execute(
                "SELECT billing.register_caller(%s,'IOT',%s,%s)",
                (f"e2e-{scope.lower()}-{suffix}", scope, hashlib.sha256(token.encode()).hexdigest()),
            )
            files[scope] = _write_token(secrets_dir, f"{scope.lower()}.token", token)

    port = _free_port()
    app = create_billing_app(store=PostgresBillingStore(_service_connection))
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    thread = threading.Thread(target=server.run, name="billing-e2e-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "收费服务没起来"
        time.sleep(0.05)
    try:
        yield {
            "url": f"http://127.0.0.1:{port}",
            "meter_token": read_token(files["METER"]),
            "admin_token": read_token(files["ADMIN"]),
        }
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture(autouse=True)
def _reset_meter():
    yield
    configure(None)


def _bailian_reply(prompt: int, completion: int):
    """假百炼：返回带 usage 的 OpenAI 兼容 JSON。"""
    payload = json.dumps(
        {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion},
        }
    ).encode()

    def transport(endpoint, token, body, timeout, **kwargs):
        return payload

    return transport


def _expected_cost(prompt: int, completion: int) -> str:
    cost = (prompt * INPUT_PRICE + completion * OUTPUT_PRICE) / Decimal(1_000_000)
    return f"{cost:.6f}"


def _summary_rows(service, tenant_id: str) -> list[dict]:
    admin = BillingClient(base_url=service["url"], token=service["admin_token"], timeout=5)
    today = datetime.now(BEIJING).date().isoformat()
    summary = admin.admin(
        "GET", "/v1/admin/usage/summary", query={"from": today, "to": today, "tenant_id": tenant_id}
    )
    assert summary["truncated"] is False
    return summary["rows"]


BODY = json.dumps({"model": MODEL, "messages": []}).encode()


def test_metered_call_lands_in_admin_summary(billing_service, tmp_path):
    suffix = secrets.token_hex(6)
    tenant_id = f"e2e-org-{suffix}"
    configure(
        BillingClient(
            base_url=billing_service["url"],
            token=billing_service["meter_token"],
            spool_dir=tmp_path / "spool",
        )
    )
    send = metered_transport(_bailian_reply(12_000, 3_000))
    with billing_call(
        "KB_RECOGNITION", tenant_id=tenant_id, source_id=f"e2e-job-{suffix}", object_ids=["u1"]
    ):
        raw = send("https://bailian.invalid/v1/chat/completions", "provider-token", BODY, 60.0)
    assert json.loads(raw)["usage"]["prompt_tokens"] == 12_000

    rows = _summary_rows(billing_service, tenant_id)
    assert [
        (r["feature_code"], r["model_code"], r["outcome"], r["payer"], r["calls"], r["cost_yuan"])
        for r in rows
    ] == [("KB_RECOGNITION", MODEL, "SUCCEEDED", "TENANT", 1, _expected_cost(12_000, 3_000))]
    assert (rows[0]["input_tokens"], rows[0]["output_tokens"], rows[0]["unpriced_calls"]) == (
        12_000,
        3_000,
        0,
    )
    # 已放行的调用有用量，不会出现在“未回报”里；留存目录没有积压
    assert not list((tmp_path / "spool").glob("*.json"))


def test_outage_then_recovery(billing_service, tmp_path):
    suffix = secrets.token_hex(6)
    tenant_id = f"e2e-org-{suffix}"
    spool = tmp_path / "spool"
    # 收费服务“挂了”：指向一个没人监听的端口
    configure(
        BillingClient(
            base_url=f"http://127.0.0.1:{_free_port()}", token=billing_service["meter_token"], spool_dir=spool
        )
    )
    send = metered_transport(_bailian_reply(10_000, 2_000))
    with billing_call("KB_RECOGNITION", tenant_id=tenant_id, source_id=f"e2e-job-{suffix}"):
        raw = send("https://bailian.invalid/v1/chat/completions", "provider-token", BODY, 60.0)
    assert json.loads(raw)["usage"]["completion_tokens"] == 2_000  # 模型调用照常完成
    assert len(list(spool.glob("*.json"))) == 1
    assert _summary_rows(billing_service, tenant_id) == []

    # 服务恢复：同一个留存目录交给指向真服务的客户端补报
    recovered = BillingClient(
        base_url=billing_service["url"], token=billing_service["meter_token"], spool_dir=spool
    )
    assert recovered.flush() == 1
    assert not list(spool.glob("*.json"))
    rows = _summary_rows(billing_service, tenant_id)
    assert [(r["outcome"], r["calls"], r["cost_yuan"]) for r in rows] == [
        ("SUCCEEDED", 1, _expected_cost(10_000, 2_000))
    ]
    assert recovered.flush() == 0
    assert [r["calls"] for r in _summary_rows(billing_service, tenant_id)] == [1]
