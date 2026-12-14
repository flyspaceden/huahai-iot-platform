"""整条链路：真库 + 真收费服务进程 + 真客户端 + 假百炼（第一期两条 + 第二期真拦截一条）。

前提：本地专用测试库（scripts/dev/live_test_db.sh up，写好 .local/farm-dev/owner-dsn）。
模块夹具以属主身份应用 110、登记一个 METER 和一个 ADMIN 调用方（令牌写进 0600 文件），
再把收费服务（store 以 SET ROLE huahai_billing_service 连接）起在 127.0.0.1 的空闲端口上。
用量表只追加，所以每个用例的公司编号、来源编号都带随机后缀，互不干扰。
第二期用例要换总开关、留下订单和权益，会让按全表计数的迁移用例失准，所以不碰这个库：
在同一个本地实例里临时建一个空库，只装 110、113–115，用完连库一起删掉。"""

import functools
import hashlib
import json
import os
import secrets
import shutil
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg
import pytest
import uvicorn
from billing_pg import MIGRATION, ROOT
from psycopg import sql
from psycopg.conninfo import make_conninfo

from huahai_billing.app import create_billing_app
from huahai_billing.client import BillingClient
from huahai_billing.files import read_token
from huahai_billing.meter import BillingDenied, billing_call, check, configure, metered_transport
from huahai_billing.store import PostgresBillingStore

OWNER_DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
BEIJING = timezone(timedelta(hours=8))
MODEL = "qwen3.8-flash"
PHASE2 = (
    "sql/baseline/next/113_billing_entitlement_tables.sql",
    "sql/baseline/next/114_billing_membership.sql",
    "sql/baseline/next/115_billing_enforcement.sql",
)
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


def _service_connection(dsn: str | None = None) -> psycopg.Connection:
    connection = psycopg.connect(dsn or _owner_dsn(), autocommit=False, connect_timeout=3)
    connection.execute("SET ROLE huahai_billing_service")
    connection.commit()
    return connection


def _start_service(port: int, dsn: str | None = None):
    """在 127.0.0.1:port 起一个收费服务，返回停掉它的函数（停完端口不再有人监听）。"""
    app = create_billing_app(store=PostgresBillingStore(functools.partial(_service_connection, dsn)))
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    thread = threading.Thread(target=server.run, name="billing-e2e-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "收费服务没起来"
        time.sleep(0.05)

    def stop() -> None:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "收费服务没停下"

    return stop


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
    stop = _start_service(port)
    try:
        yield {
            "url": f"http://127.0.0.1:{port}",
            "meter_token": read_token(files["METER"]),
            "admin_token": read_token(files["ADMIN"]),
        }
    finally:
        stop()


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


class _Clock:
    """客户端用的假时钟：连不上后断路 30 秒，测试里直接拨过去，不真等。"""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _used_points(dsn: str, tenant_id: str) -> Decimal:
    with psycopg.connect(dsn, autocommit=True) as connection:
        value = connection.execute(
            "SELECT used_points - reset_baseline FROM billing.week_ledger "
            "WHERE system_code='IOT' AND tenant_id=%s AND week_start=billing._week_start(clock_timestamp())",
            (tenant_id,),
        ).fetchone()
    return value[0] if value else Decimal(0)


def _set_mode(admin: BillingClient, value: str) -> None:
    admin.admin(
        "PUT",
        "/v1/admin/settings/ENFORCEMENT_MODE",
        body={"value": value, "reason": "整链验证", "actor": "e2e-tester"},
    )


@pytest.fixture
def phase2_db():
    """临时空库：装 110、113–115，登记 METER 和 ADMIN 调用方；用完删库。"""
    if not OWNER_DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    name = f"huahai_billing_e2e_{secrets.token_hex(4)}"
    with psycopg.connect(_owner_dsn(), autocommit=True) as server:
        assert server.info.host == "127.0.0.1"
        server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    dsn = make_conninfo(_owner_dsn(), dbname=name)
    try:
        tokens = {}
        with psycopg.connect(dsn, autocommit=True) as connection:
            for migration in (MIGRATION, *PHASE2):
                connection.execute((ROOT / migration).read_text())
            for scope in ("METER", "ADMIN"):
                tokens[scope] = secrets.token_hex(32)
                connection.execute(
                    "SELECT billing.register_caller(%s,'IOT',%s,%s)",
                    (f"e2e-{scope.lower()}", scope, hashlib.sha256(tokens[scope].encode()).hexdigest()),
                )
        yield {"dsn": dsn, "meter_token": tokens["METER"], "admin_token": tokens["ADMIN"]}
    finally:
        with psycopg.connect(_owner_dsn(), autocommit=True) as server:
            server.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def test_phase2_enforce_end_to_end(phase2_db, tmp_path):
    dsn = phase2_db["dsn"]
    suffix = secrets.token_hex(6)
    tenant_id = f"e2e-org-{suffix}"
    paid_pond, other_pond = f"pond-a-{suffix}", f"pond-b-{suffix}"
    spool = tmp_path / "spool"
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    stop = _start_service(port, dsn)
    admin = BillingClient(base_url=url, token=phase2_db["admin_token"], timeout=5)
    clock = _Clock()
    meter = BillingClient(base_url=url, token=phase2_db["meter_token"], spool_dir=spool, clock=clock)
    configure(meter)
    model_calls = []

    def bailian(endpoint, token, body, timeout, **kwargs):
        model_calls.append(endpoint)
        return _bailian_reply(12_000, 3_000)(endpoint, token, body, timeout)

    send = metered_transport(bailian)

    def recognise(source_id: str, object_id: str) -> bytes:
        with billing_call("KB_RECOGNITION", tenant_id=tenant_id, source_id=source_id, object_ids=[object_id]):
            return send("https://bailian.invalid/v1/chat/completions", "provider-token", BODY, 60.0)

    points_per_call = Decimal(_expected_cost(12_000, 3_000)) * 100  # 鱼塘类别倍率 1、拍照识别功能倍率 1
    try:
        # 1. 只记账档：和第一期一样，没开通也照常调用
        _set_mode(admin, "METER_ONLY")
        recognise(f"e2e-meter-{suffix}", paid_pond)
        assert len(model_calls) == 1

        # 2. 换真拦截：没开通的对象被拒，假模型没被调用，预查也说不行
        _set_mode(admin, "ENFORCE")
        with pytest.raises(BillingDenied) as denied:
            recognise(f"e2e-job-{suffix}", paid_pond)
        assert (denied.value.reason, denied.value.denied_objects) == ("NOT_ENTITLED", (paid_pond,))
        assert len(model_calls) == 1
        decision = check("KB_RECOGNITION", tenant_id=tenant_id, object_ids=[paid_pond])
        assert (decision.allowed, decision.reason, decision.reachable) == (False, "NOT_ENTITLED", True)

        # 3. 平台核定两口塘 → 只给其中一口建年付单 → 确认到账
        for object_id in (paid_pond, other_pond):
            admin.admin(
                "PUT",
                f"/v1/admin/tenants/{tenant_id}/objects/{object_id}",
                body={
                    "display_name": object_id,
                    "category_code": "FISH",
                    "area_value": "1",
                    "area_unit": "MU",
                    "reason": "现场核定",
                    "expected_version": 0,
                    "actor": "e2e-tester",
                },
            )
        order = admin.admin(
            "POST",
            f"/v1/admin/tenants/{tenant_id}/orders",
            body={
                "kind": "OPEN",
                "cycle": "YEAR",
                "object_ids": [paid_pond],
                "command_id": str(uuid.uuid4()),
                "actor": "e2e-tester",
                "actor_kind": "PLATFORM",
            },
        )
        assert order["status"] == "PENDING"
        confirmed = admin.admin(
            "POST", f"/v1/admin/orders/{order['order_id']}/confirm", body={"actor": "e2e-tester"}
        )
        assert confirmed["status"] == "ACTIVE"

        # 4. 同一操作（同一调用编号）重来：放行、模型被调用、额度百分比大于 0；没买的那口塘仍被拒
        recognise(f"e2e-job-{suffix}", paid_pond)
        assert len(model_calls) == 2
        quota = meter.quota(tenant_id)
        assert quota["mode"] == "ENFORCE" and quota["status"] == "ACTIVE"
        assert quota["entitled_object_ids"] == [paid_pond]
        assert quota["percent"] > 0
        assert _used_points(dsn, tenant_id) == points_per_call
        with pytest.raises(BillingDenied):
            recognise(f"e2e-other-{suffix}", other_pond)
        assert len(model_calls) == 2

        # 5. 停掉收费服务：预查和调用都放行，用量留在本地
        stop()
        stop = None
        decision = check("KB_RECOGNITION", tenant_id=tenant_id, object_ids=[other_pond])
        assert (decision.allowed, decision.reachable) == (True, False)
        recognise(f"e2e-outage-{suffix}", other_pond)
        assert len(model_calls) == 3
        spooled = list(spool.glob("*.json"))
        assert len(spooled) == 1
        kept = tmp_path / "kept.json"
        shutil.copy(spooled[0], kept)

        # 6. 重启后补报：额度只扣一次（同一笔再补报一遍也不再扣）
        stop = _start_service(port, dsn)
        clock.now += 31  # 过了断路期
        before = _used_points(dsn, tenant_id)
        assert meter.flush() == 1
        assert not list(spool.glob("*.json"))
        assert _used_points(dsn, tenant_id) == before + points_per_call
        shutil.copy(kept, spool / spooled[0].name)
        assert meter.flush() == 1  # 服务端认出是同一调用，不再记
        assert meter.flush() == 0
        assert _used_points(dsn, tenant_id) == before + points_per_call
    finally:
        if stop is not None:
            stop()
