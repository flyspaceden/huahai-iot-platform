# ruff: noqa: F811
"""收费服务 store 对真库：数据真的提交进本地测试库（用量表只追加，所以每个用例的编号带随机后缀）。

前提：本地专用测试库（scripts/dev/live_test_db.sh up，写好 .local/farm-dev/owner-dsn）。
store 的连接以 huahai_billing_service 身份执行，只能调授权给它的函数。"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
from billing_pg import MIGRATION, ROOT, apply, billing_db, register  # noqa: F401  （billing_db 是夹具）

from huahai_billing.store import PostgresBillingStore, StoreError

OWNER_DSN_FILE = ROOT / ".local/farm-dev/owner-dsn"
RUNTIME_DSN_FILE = ROOT / ".local/farm-dev/runtime-dsn"
BEIJING = timezone(timedelta(hours=8))


def dsn(path: Path) -> str:
    return path.read_text().strip()


@pytest.fixture(scope="module")
def tokens():
    if not OWNER_DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    meter, admin = secrets.token_hex(32), secrets.token_hex(32)
    with psycopg.connect(dsn(OWNER_DSN_FILE), autocommit=True) as connection:
        assert connection.info.dbname == "huahai_farm_local_20261015"
        assert connection.info.host == "127.0.0.1"
        connection.execute((ROOT / MIGRATION).read_text())
        for caller, scope, token in (
            ("store-test-meter", "METER", meter),
            ("store-test-admin", "ADMIN", admin),
        ):
            connection.execute(
                "SELECT billing.register_caller(%s,'IOT',%s,%s)",
                (caller, scope, hashlib.sha256(token.encode()).hexdigest()),
            )
    return {
        "meter": hashlib.sha256(meter.encode()).hexdigest(),
        "admin": hashlib.sha256(admin.encode()).hexdigest(),
    }


def service_connection():
    connection = psycopg.connect(dsn(OWNER_DSN_FILE), autocommit=False, connect_timeout=3)
    connection.execute("SET ROLE huahai_billing_service")
    connection.commit()
    return connection


def test_real_roundtrip(tokens):
    store = PostgresBillingStore(service_connection)
    suffix = secrets.token_hex(6)
    call = {
        "system": "IOT",
        "feature": "KB_RECOGNITION",
        "source_id": f"store-{suffix}",
        "attempt": 1,
        "seq": 1,
        "tenant_id": f"t2-{suffix}",
        "object_ids": ["unit-1"],
        "model": "qwen3.8-flash",
    }
    assert store.authorize(tokens["meter"], call) == {"allowed": True, "mode": "METER_ONLY", "reason": None}
    usage = {**call, "outcome": "SUCCEEDED", "input_tokens": 1000000, "output_tokens": 0}
    assert store.record_usage(tokens["meter"], usage) == {
        "recorded": True,
        "cost_yuan": "0.800000",
        "priced": True,
    }
    today = datetime.now(BEIJING).date().isoformat()
    summary = store.usage_summary(
        tokens["admin"], {"from": today, "to": today, "tenant_id": call["tenant_id"]}
    )
    assert [(r["feature_code"], r["calls"], r["cost_yuan"]) for r in summary["rows"]] == [
        ("KB_RECOGNITION", 1, "0.800000")
    ]
    with pytest.raises(StoreError) as caught:
        store.models(tokens["meter"])
    assert (caught.value.status, caught.value.code) == (403, "BILLING_SCOPE_FORBIDDEN")
    with pytest.raises(StoreError) as caught:
        store.record_usage(tokens["meter"], {**usage, "outcome": "OK"})
    assert (caught.value.status, caught.value.code) == (422, "BILLING_REQUEST_INVALID")
    # 管理令牌不能放行、不能记用量
    for method, body in ((store.authorize, call), (store.record_usage, usage)):
        with pytest.raises(StoreError) as caught:
            method(tokens["admin"], {**body, "source_id": f"by-admin-{suffix}"})
        assert (caught.value.status, caught.value.code) == (403, "BILLING_SCOPE_FORBIDDEN")


def test_unknown_token_is_401(tokens):
    with pytest.raises(StoreError) as caught:
        PostgresBillingStore(service_connection).models(hashlib.sha256(b"unknown").hexdigest())
    assert (caught.value.status, caught.value.code) == (401, "BILLING_UNAUTHORIZED")


def test_unreachable_database_is_503():
    def broken():
        raise psycopg.OperationalError("connection refused to secret-host")

    with pytest.raises(StoreError) as caught:
        PostgresBillingStore(broken).models("0" * 64)
    assert (caught.value.status, caught.value.code) == (503, "BILLING_UNAVAILABLE")
    assert "secret" not in str(caught.value)


class _Savepoint:
    """把夹具里那一个事务当成 store 的“新连接”：每次打开开一个保存点并切到服务角色，
    commit 释放保存点（数据留在外层事务里，用例结束整体回滚），没提交就关闭则回到保存点。
    这样第二期的迁移和订单、权益都不会提交进共用的本地测试库。"""

    def __init__(self, connection):
        self._c = connection
        self._done = False
        connection.execute("SAVEPOINT store_call")
        connection.execute("SET LOCAL ROLE huahai_billing_service")

    isolation_level = property(lambda self: None, lambda self, value: None)

    def execute(self, *args):
        return self._c.execute(*args)

    def commit(self):
        self._c.execute("RELEASE SAVEPOINT store_call")
        self._c.execute("RESET ROLE")
        self._done = True

    def rollback(self):
        if not self._done:
            self._c.execute("ROLLBACK TO SAVEPOINT store_call")
            self._c.execute("RELEASE SAVEPOINT store_call")
            self._done = True

    def close(self):
        self.rollback()


@pytest.fixture
def phase2(billing_db):
    for path in (
        "sql/baseline/next/113_billing_entitlement_tables.sql",
        "sql/baseline/next/114_billing_membership.sql",
        "sql/baseline/next/115_billing_enforcement.sql",
    ):
        apply(billing_db, path)
    store = PostgresBillingStore(lambda: _Savepoint(billing_db))
    return store, register(billing_db, "p2-admin", "ADMIN"), register(billing_db, "p2-meter", "METER")


def test_phase2_open_confirm_quota(phase2):
    store, admin, meter = phase2
    item = store.object_save(
        admin,
        "org-1",
        "pond-1",
        {
            "display_name": "一号塘",
            "category_code": "FISH",
            "area_value": "16",
            "area_unit": "MU",
            "reason": "现场核定",
            "expected_version": 0,
            "actor": "admin:1",
        },
    )
    assert (item["units"], item["status"]) == (16, "VERIFIED")
    order = store.order_create(
        admin,
        "org-1",
        {
            "kind": "OPEN",
            "cycle": "MONTH",
            "object_ids": ["pond-1"],
            "command_id": "cmd-1",
            "actor": "admin:1",
            "actor_kind": "PLATFORM",
        },
    )
    assert (order["status"], order["payable_fen"]) == ("PENDING", 16000)
    # 记账令牌不能确认到账
    with pytest.raises(StoreError) as caught:
        store.order_confirm(meter, order["order_id"], {"actor": "admin:1"})
    assert (caught.value.status, caught.value.code) == (403, "BILLING_SCOPE_FORBIDDEN")
    assert store.order_confirm(admin, order["order_id"], {"actor": "admin:1"})["status"] == "ACTIVE"
    quota = store.tenant_quota(meter, "org-1")
    assert (quota["status"], quota["entitled_object_ids"]) == ("ACTIVE", ["pond-1"])
    # 已有生效订单再建同样的单不冲突，但对象没核定 → 409
    with pytest.raises(StoreError) as caught:
        store.quote(admin, "org-1", {"kind": "OPEN", "cycle": "MONTH", "object_ids": ["pond-x"]})
    assert (caught.value.status, caught.value.code) == (409, "BILLING_NOT_VERIFIED")


def test_check_contract_passes(phase2):
    phase2[0].check_contract()
    # 没有函数执行权限的身份（农事运行账号）起不来
    with pytest.raises(RuntimeError, match="BILLING_CONTRACT_REQUIRED"):
        PostgresBillingStore(
            lambda: psycopg.connect(dsn(RUNTIME_DSN_FILE), autocommit=False)
        ).check_contract()
