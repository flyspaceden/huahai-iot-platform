# ruff: noqa: F811
"""AI 收费第二期 Task 3：迁移 115（放行规则、预查、扣额度、额度查询、观察清单）。

只测主流程、钱和额度只扣一次：只记账档和第一期一致（含回退恢复第一期原文）、观察档只记不拦、
真拦截按对象 / 公司判断（没开通 / 已到期 / 额度用完）、同一调用补报只扣一次、点数取最高倍率、
重置与加量包、周中到期基础额度不往下掉、第一次用完自动送只送一次、补报算进发生的那一周、重试重新判断。
前提：本地专用测试库；每个用例一个事务（夹具先执行 110，这里再执行 113、114、115），结束回滚。
测试不改时钟：日期场景直接改库里存的时间（权益起止）。"""

from datetime import timedelta
from decimal import Decimal

import psycopg
import pytest
from billing_pg import apply, billing_db, register  # noqa: F401  （billing_db 是夹具）
from psycopg.types.json import Jsonb

UP113 = "sql/baseline/next/113_billing_entitlement_tables.sql"
UP114 = "sql/baseline/next/114_billing_membership.sql"
UP = "sql/baseline/next/115_billing_enforcement.sql"
DOWN = "sql/baseline/next/rollback/115_billing_enforcement_down.sql"
DOWN114 = "sql/baseline/next/rollback/114_billing_membership_down.sql"
DOWN113 = "sql/baseline/next/rollback/113_billing_entitlement_tables_down.sql"
UP116 = "sql/baseline/next/116_ai_report_unit_access.sql"
DOWN116 = "sql/baseline/next/rollback/116_ai_report_unit_access_down.sql"
TENANT = "org-1"


def call(c, fn, *args):
    """以运行角色调用接口函数（顺带验证授权），调完回到属主（出错时由 fails() 的保存点回滚角色）。"""
    marks = ",".join(["%s"] * len(args))
    c.execute("SET LOCAL ROLE huahai_billing_service")
    value = c.execute(f"SELECT billing.{fn}({marks}) AS value", args).fetchone()[0]
    c.execute("RESET ROLE")
    return value


def one(c, sql, *args):
    return c.execute(sql, args).fetchone()[0]


def row(c, sql, *args):
    return c.execute(sql, args).fetchone()


@pytest.fixture
def db(billing_db):
    apply(billing_db, UP113)
    apply(billing_db, UP114)
    apply(billing_db, UP)
    apply(billing_db, UP)  # 可重复执行
    return billing_db


@pytest.fixture
def tokens(db):
    admin = register(db, "t-admin", "ADMIN")
    meter = register(db, "t-meter", "METER")
    # 按次计价的测试模型：每次 0.01 元，calls=n → 成本 0.01n 元 = n 分（价格从年初起生效，补报上周的也有成本）
    db.execute(
        "INSERT INTO billing.models(model_code, provider, meter_kind, display_name) "
        "VALUES ('test-call','test','CALL','test-call')"
    )
    db.execute(
        "INSERT INTO billing.model_prices(model_code, effective_from, unit_price, created_by) "
        "VALUES ('test-call','2026-01-01+08',0.01,'tester')"
    )
    return admin, meter


def mode(c, value):
    c.execute("UPDATE billing.settings SET value=%s WHERE setting_key='ENFORCEMENT_MODE'", (Jsonb(value),))


def verify(c, admin, object_id, area=1, category="FISH", unit="MU"):
    call(
        c,
        "admin_object_save",
        admin,
        TENANT,
        object_id,
        Jsonb(
            {
                "display_name": object_id,
                "category_code": category,
                "area_value": str(area),
                "area_unit": unit,
                "reason": "现场核定",
                "expected_version": 0,
                "actor": "tester",
            }
        ),
    )


def gift(c, admin, objects, command):
    call(
        c,
        "admin_grant",
        admin,
        Jsonb(
            {
                "scope": "TENANT",
                "tenant_id": TENANT,
                "kind": "OBJECT_DAYS",
                "object_ids": objects,
                "days": 30,
                "campaign": "测试",
                "reason": "测试",
                "actor": "tester",
                "command_id": command,
            }
        ),
    )


def request(source, objects=(), feature="KB_RECOGNITION", tenant=TENANT, **extra):
    return {
        "system": "IOT",
        "feature": feature,
        "source_id": source,
        "attempt": 1,
        "seq": 1,
        "tenant_id": tenant,
        "object_ids": list(objects),
        "model": "test-call",
        **extra,
    }


def authorize(c, meter, source, objects=(), **extra):
    return call(c, "authorize", meter, Jsonb(request(source, objects, **extra)))


def usage(c, meter, source, calls, objects=(), **extra):
    return call(
        c, "record_usage", meter, Jsonb(request(source, objects, outcome="SUCCEEDED", calls=calls, **extra))
    )


def used(c, week_offset=0):
    return one(
        c,
        "SELECT (SELECT used_points - reset_baseline FROM billing.week_ledger WHERE tenant_id=%s "
        "AND week_start = billing._week_start(clock_timestamp()) + %s)",
        TENANT,
        7 * week_offset,
    )


def quota(c, token):
    return call(c, "tenant_quota", token, TENANT)


def test_meter_only_matches_phase1(db, tokens):
    admin, meter = tokens
    phase1 = {"allowed": True, "mode": "METER_ONLY", "reason": None}
    assert authorize(db, meter, "s1", ["p1"]) == {**phase1, "denied_objects": []}
    assert row(db, "SELECT decision, mode, would_deny FROM billing.authorizations WHERE source_id='s1'") == (
        "ALLOW",
        "METER_ONLY",
        None,
    )
    assert call(
        db,
        "check",
        admin,
        Jsonb({"system": "IOT", "feature": "KB_RECOGNITION", "tenant_id": TENANT, "object_ids": ["p1"]}),
    ) == {**phase1, "denied_objects": []}
    assert quota(db, meter)["percent"] is None and quota(db, admin)["status"] == "NONE"

    # 回退恢复第一期的原文：应答回到三项，新函数删掉；可再执行 115
    apply(db, DOWN)
    apply(db, DOWN)
    assert authorize(db, meter, "s2", ["p1"]) == phase1
    assert one(db, "SELECT to_regprocedure('billing.check(text, jsonb)')") is None
    assert one(db, "SELECT to_regprocedure('billing._decide(text, text, text, text[], timestamptz)')") is None
    apply(db, UP)
    assert authorize(db, meter, "s3")["denied_objects"] == []


def test_observe_records_would_deny(db, tokens):
    admin, meter = tokens
    mode(db, "OBSERVE")
    verify(db, admin, "p1")
    answer = authorize(db, meter, "s1", ["p1"])
    assert (
        answer["allowed"] is True and answer["mode"] == "OBSERVE" and answer["would_deny"] == "NOT_ENTITLED"
    )
    assert answer["reason"] is None
    assert row(
        db,
        "SELECT decision, mode, reason, would_deny, denied_objects FROM billing.authorizations "
        "WHERE source_id='s1'",
    ) == ("ALLOW", "OBSERVE", None, "NOT_ENTITLED", ["p1"])
    watch = call(db, "admin_watchlist", admin, Jsonb({"days": 7}))
    assert watch["would_deny"] == [
        {"tenant_id": TENANT, "feature_code": "KB_RECOGNITION", "reason": "NOT_ENTITLED", "count": 1}
    ]
    # 没开通的公司：上周 10 点（0.10 元 × 倍率 1）÷ 1 亩鱼塘一周 46.1538 点 → 21%
    last_week = one(db, "SELECT clock_timestamp() - interval '7 days'")
    usage(db, meter, "s-last", 10, occurred_at=last_week.isoformat())
    assert call(db, "admin_watchlist", admin, None)["projection"] == [{"tenant_id": TENANT, "percent": 21}]


def test_enforce_denies_unentitled_and_lists_objects(db, tokens):
    admin, meter = tokens
    mode(db, "ENFORCE")
    verify(db, admin, "p1")
    verify(db, admin, "p2")
    gift(db, admin, ["p1"], "g1")
    answer = authorize(db, meter, "s1", ["p2", "p1"])
    assert answer == {"allowed": False, "mode": "ENFORCE", "reason": "NOT_ENTITLED", "denied_objects": ["p2"]}
    assert row(
        db, "SELECT decision, reason, denied_objects FROM billing.authorizations WHERE source_id='s1'"
    ) == ("DENY", "NOT_ENTITLED", ["p2"])
    assert authorize(db, meter, "s2", ["p1"])["allowed"] is True

    # 预查同样判断、不写表
    rows = one(db, "SELECT count(*) FROM billing.authorizations")
    check = call(
        db,
        "check",
        meter,
        Jsonb({"system": "IOT", "feature": "KB_RECOGNITION", "tenant_id": TENANT, "object_ids": ["p2"]}),
    )
    assert (check["allowed"], check["reason"], check["denied_objects"]) == (False, "NOT_ENTITLED", ["p2"])
    assert one(db, "SELECT count(*) FROM billing.authorizations") == rows

    db.execute(
        "UPDATE billing.entitlements SET starts_at=clock_timestamp()-interval '2 days', "
        "ends_at=clock_timestamp()-interval '1 day' WHERE object_id='p1'"
    )
    expired = authorize(db, meter, "s3", ["p1"])
    assert (expired["allowed"], expired["reason"], expired["denied_objects"]) == (False, "EXPIRED", ["p1"])
    assert authorize(db, meter, "s4", ["p2"], feature="POND_MAP")["allowed"] is True


def test_objectless_call_needs_any_entitlement(db, tokens):
    admin, meter = tokens
    mode(db, "ENFORCE")
    verify(db, admin, "p1")
    assert authorize(db, meter, "s1")["reason"] == "NOT_ENTITLED"
    assert authorize(db, meter, "s2", tenant=None)["allowed"] is True  # 不带公司的调用一律放行
    gift(db, admin, ["p1"], "g1")
    assert authorize(db, meter, "s3") == {
        "allowed": True,
        "mode": "ENFORCE",
        "reason": None,
        "denied_objects": [],
    }


def test_usage_replay_charges_once(db, tokens):
    admin, meter = tokens
    verify(db, admin, "p1")
    gift(db, admin, ["p1"], "g1")
    first = usage(db, meter, "s1", 5, ["p1"])
    again = usage(db, meter, "s1", 5, ["p1"])
    assert (first["recorded"], again["recorded"]) == (True, False)
    assert used(db) == Decimal("5")
    assert row(
        db, "SELECT charged, points::text, category_code FROM billing.usage_records WHERE source_id='s1'"
    ) == (True, "5.000000", "FISH")


def test_points_use_highest_multiplier(db, tokens):
    admin, meter = tokens
    verify(db, admin, "p1", 1, "FISH")
    verify(db, admin, "k1", 100, "KOI", "SQM")
    gift(db, admin, ["p1", "k1"], "g1")
    usage(db, meter, "s1", 1)
    assert row(
        db,
        "SELECT points::text, category_code, category_multiplier::text FROM billing.usage_records "
        "WHERE source_id='s1'",
    ) == ("10.000000", "KOI", "10.000")
    usage(db, meter, "s2", 1, ["p1"])  # 带了对象：只看这个对象的倍率
    assert one(db, "SELECT points FROM billing.usage_records WHERE source_id='s2'") == Decimal("1")
    assert used(db) == Decimal("11")


def test_quota_exhausted_then_reset_then_addon(db, tokens):
    admin, meter = tokens
    mode(db, "ENFORCE")
    db.execute("""UPDATE billing.settings SET value='{"enabled":false,"ratio":0.5}'
                  WHERE setting_key='FIRST_EXHAUST_BONUS'""")
    verify(db, admin, "p1")  # 1 亩鱼塘：每周 46.1538 点
    gift(db, admin, ["p1"], "g1")
    usage(db, meter, "u1", 47, ["p1"])
    assert authorize(db, meter, "s1", ["p1"])["reason"] == "QUOTA_EXHAUSTED"
    assert quota(db, admin)["percent"] == 100

    call(
        db,
        "admin_grant",
        admin,
        Jsonb(
            {
                "scope": "TENANT",
                "tenant_id": TENANT,
                "kind": "RESET",
                "campaign": "测试",
                "reason": "测试",
                "actor": "tester",
                "command_id": "reset-1",
            }
        ),
    )
    assert authorize(db, meter, "s2", ["p1"])["allowed"] is True

    usage(db, meter, "u2", 47, ["p1"])
    assert authorize(db, meter, "s3", ["p1"])["reason"] == "QUOTA_EXHAUSTED"
    order = call(
        db,
        "admin_order_create",
        admin,
        TENANT,
        Jsonb(
            {
                "kind": "ADDON",
                "addon_ratio": 0.5,
                "command_id": "addon-1",
                "actor": "tester",
                "actor_kind": "PLATFORM",
            }
        ),
    )
    call(db, "admin_order_confirm", admin, order["order_id"], Jsonb({"actor": "tester"}))
    assert authorize(db, meter, "s4", ["p1"])["allowed"] is True


def test_base_never_drops_within_week(db, tokens):
    admin, meter = tokens
    verify(db, admin, "p1", 2)
    verify(db, admin, "p2", 2)
    gift(db, admin, ["p1", "p2"], "g1")  # 基础额度 4 × 46.1538 = 184.6152 点
    usage(db, meter, "u1", 92)
    before = quota(db, meter)
    assert before["percent"] == 49 and before["status"] == "GIFT" and before["warn"] is False
    assert before["entitled_object_ids"] == ["p1", "p2"]
    db.execute(
        "UPDATE billing.entitlements SET revoked_at=clock_timestamp() WHERE object_id='p2'"
    )  # 周中撤销
    after = quota(db, meter)
    assert after["percent"] == 49 and after["entitled_object_ids"] == ["p1"]
    assert one(db, "SELECT count(*) FROM billing.week_ledger") == 1  # 查额度不建账

    db.execute("UPDATE billing.entitlements SET ends_at=clock_timestamp() WHERE object_id='p1'")
    gone = quota(db, meter)
    assert (gone["percent"], gone["status"], gone["warn"], gone["entitled_object_ids"]) == (
        None,
        "EXPIRED",
        False,
        [],
    )


def test_first_exhaust_bonus_once(db, tokens):
    admin, meter = tokens
    mode(db, "ENFORCE")
    verify(db, admin, "p1")  # 46.1538 点；第一次用完多送 23.0769
    gift(db, admin, ["p1"], "g1")
    assert quota(db, admin)["bonus_notice"] is False
    usage(db, meter, "u1", 47, ["p1"])
    state = quota(db, admin)
    assert state["bonus_notice"] is True and state["percent"] == 67
    assert authorize(db, meter, "s1", ["p1"])["allowed"] is True
    assert row(db, "SELECT points::text, source FROM billing.week_extras") == ("23.0769", "FIRST_EXHAUST")
    assert one(db, "SELECT campaign FROM billing.grants WHERE kind='FIRST_EXHAUST'") == "第一次用完自动送"

    usage(db, meter, "u2", 30, ["p1"])
    assert authorize(db, meter, "s2", ["p1"])["reason"] == "QUOTA_EXHAUSTED"
    assert one(db, "SELECT count(*) FROM billing.week_extras") == 1

    # 到了下一周（把本周的账和送的时间挪到上周）再用完：不再送
    db.execute("UPDATE billing.week_ledger SET week_start = week_start - 7")
    db.execute("UPDATE billing.week_extras SET week_start = week_start - 7")
    db.execute(
        "UPDATE billing.tenants SET first_exhaust_bonus_at = first_exhaust_bonus_at - interval '7 days'"
    )
    assert quota(db, admin)["bonus_notice"] is False
    usage(db, meter, "u3", 47, ["p1"])
    assert authorize(db, meter, "s3", ["p1"])["reason"] == "QUOTA_EXHAUSTED"
    assert one(db, "SELECT count(*) FROM billing.grants WHERE kind='FIRST_EXHAUST'") == 1


def test_bonus_not_spent_without_enforce(db, tokens):
    admin, meter = tokens  # 默认 METER_ONLY：照扣额度，但不送
    verify(db, admin, "p1")
    gift(db, admin, ["p1"], "g1")
    usage(db, meter, "u1", 47, ["p1"])
    assert quota(db, admin)["percent"] == 100
    assert one(db, "SELECT count(*) FROM billing.grants WHERE kind='FIRST_EXHAUST'") == 0
    assert one(db, "SELECT first_exhaust_bonus_at FROM billing.tenants WHERE tenant_id=%s", TENANT) is None


def test_late_usage_goes_to_its_own_week(db, tokens):
    admin, meter = tokens
    verify(db, admin, "p1")
    gift(db, admin, ["p1"], "g1")
    db.execute("UPDATE billing.entitlements SET starts_at=clock_timestamp()-interval '14 days'")
    occurred = one(db, "SELECT clock_timestamp()") - timedelta(days=7)
    usage(db, meter, "u1", 3, ["p1"], occurred_at=occurred.isoformat())
    assert used(db, -1) == Decimal("3")
    assert used(db) is None
    assert (
        one(
            db,
            "SELECT week_start = billing._week_start(clock_timestamp()) - 7 FROM billing.usage_records "
            "WHERE source_id='u1'",
        )
        is True
    )


def test_retry_recomputes_decision(db, tokens):
    admin, meter = tokens
    mode(db, "ENFORCE")
    verify(db, admin, "p1")
    verify(db, admin, "p2")
    assert authorize(db, meter, "s1", ["p1", "p2"])["allowed"] is False
    gift(db, admin, ["p1"], "g1")
    assert authorize(db, meter, "s1", ["p1"])["allowed"] is True  # 同一调用编号重试，对象也跟着更新
    assert row(
        db,
        "SELECT decision, reason, denied_objects, object_ids FROM billing.authorizations "
        "WHERE source_id='s1'",
    ) == ("ALLOW", None, [], ["p1"])


def refused(c, path, needle):
    with pytest.raises(psycopg.Error) as caught, c.transaction():
        apply(c, path)
    assert caught.value.sqlstate == "55000" and needle in str(caught.value)


def test_rollback_guards_and_order(db):
    """上层迁移还在时下层回退拒绝、什么都不改；按 116 → 115 → 114 → 113 依次回退能走完。"""
    refused(db, DOWN114, "115 仍在")
    refused(db, DOWN113, "114 仍在")
    assert one(db, "SELECT to_regprocedure('billing.tenant_quota(text, text)')") is not None
    assert one(db, "SELECT to_regprocedure('billing._ledger(text, text, date)')") is not None

    apply(db, UP116)
    apply(db, DOWN116)
    apply(db, DOWN)
    refused(db, DOWN113, "114 仍在")  # 115 回退后 114 仍挡着 113
    apply(db, DOWN114)
    apply(db, DOWN114)  # 可重复执行
    assert one(db, "SELECT to_regclass('billing.grant_batches')") is None
    apply(db, DOWN113)
    assert one(db, "SELECT to_regclass('billing.orders')") is None
    assert one(db, "SELECT to_regprocedure('billing.authorize(text, jsonb)')") is not None
