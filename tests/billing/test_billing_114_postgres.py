# ruff: noqa: F811
"""AI 收费第二期 Task 2：迁移 114（面积核定、报价、订单、赠送、试用、公司会员总览）。

只测主流程、钱和权益只生效一次：到期日算法、报价金额、未核定不能下单、
确认到账幂等（含退款按 command_id 只记一次）、
续费接续并保持锚定日、加塘补差、优惠只取最多的一种、赠送期内开通从赠送到期起算、批量赠送、试用、
类别参数 apply_now、待确认订单过期顺手取消（含同时只能有一张待确认开通单）。
前提：本地专用测试库；每个用例一个事务（夹具先执行 110，这里再执行 113、114），结束回滚。
测试不改时钟：日期场景直接改库里存的时间（tenants / 订单 / 权益）。"""

from datetime import date, datetime, timedelta

import psycopg
import pytest
from billing_pg import apply, billing_db, register  # noqa: F401  （billing_db 是夹具）
from psycopg.types.json import Jsonb

UP113 = "sql/baseline/next/113_billing_entitlement_tables.sql"
UP = "sql/baseline/next/114_billing_membership.sql"
DOWN = "sql/baseline/next/rollback/114_billing_membership_down.sql"


def call(c, fn, *args):
    """以运行角色调用接口函数（顺带验证授权），调完回到属主（出错时由 fails() 的保存点回滚角色）。"""
    marks = ",".join(["%s"] * len(args))
    c.execute("SET LOCAL ROLE huahai_billing_service")
    value = c.execute(f"SELECT billing.{fn}({marks}) AS value", args).fetchone()[0]
    c.execute("RESET ROLE")
    return value


def fails(c, reason, fn, *args):
    with pytest.raises(psycopg.Error) as caught, c.transaction():
        call(c, fn, *args)
    assert reason in str(caught.value)


def one(c, sql, *args):
    return c.execute(sql, args).fetchone()[0]


def at(text):
    return datetime.fromisoformat(text)


@pytest.fixture
def db(billing_db):
    apply(billing_db, UP113)
    apply(billing_db, UP)
    apply(billing_db, UP)  # 可重复执行
    return billing_db


@pytest.fixture
def admin(db):
    return register(db, "t-admin", "ADMIN")


def verify(c, token, tenant, object_id, area, category="FISH", unit="MU", version=0, **extra):
    body = {
        "display_name": object_id,
        "category_code": category,
        "area_value": str(area),
        "area_unit": unit,
        "reason": "现场核定",
        "expected_version": version,
        "actor": "tester",
        **extra,
    }
    return call(c, "admin_object_save", token, tenant, object_id, Jsonb(body))


def quote(c, token, tenant, kind, objects=None, cycle=None, **extra):
    body = {
        "kind": kind,
        **({"cycle": cycle} if cycle else {}),
        **({"object_ids": objects} if objects else {}),
        **extra,
    }
    return call(c, "admin_quote", token, tenant, Jsonb(body))


def create(c, token, tenant, kind, objects=None, cycle=None, command="cmd-1", **extra):
    body = {
        "kind": kind,
        **({"cycle": cycle} if cycle else {}),
        **({"object_ids": objects} if objects else {}),
        "command_id": command,
        "actor": "tester",
        "actor_kind": "PLATFORM",
        **extra,
    }
    return call(c, "admin_order_create", token, tenant, Jsonb(body))


def confirm(c, token, order, **extra):
    return call(c, "admin_order_confirm", token, order["order_id"], Jsonb({"actor": "tester", **extra}))


def grant(c, token, kind, scope="TENANT", command="grant-1", **extra):
    body = {
        "scope": scope,
        "kind": kind,
        "campaign": "测试活动",
        "reason": "测试",
        "actor": "tester",
        "command_id": command,
        **extra,
    }
    return call(c, "admin_grant", token, Jsonb(body))


def test_end_date_examples(db):
    for args, expected in (
        (("2026-12-08", 1, 8), date(2027, 1, 8)),
        (("2026-01-31", 1, 31), date(2026, 2, 28)),
        (("2026-02-28", 1, 31), date(2026, 3, 31)),
    ):
        assert one(db, "SELECT billing._end_date(%s::date,%s,%s)", *args) == expected, args


def test_quote_month_and_year(db, admin):
    verify(db, admin, "org-1", "p1", 16)
    verify(db, admin, "org-1", "p2", 10)
    month = quote(db, admin, "org-1", "OPEN", ["p1", "p2"], "MONTH")
    assert (month["list_fen"], month["discount_fen"], month["payable_fen"]) == (26000, 0, 26000)
    assert month["promotion"] is None
    assert {(i["object_id"], i["units"], i["subtotal_fen"]) for i in month["items"]} == {
        ("p1", 16, 16000),
        ("p2", 10, 10000),
    }
    assert quote(db, admin, "org-1", "OPEN", ["p1", "p2"], "YEAR")["payable_fen"] == 260000


def test_unverified_object_cannot_be_ordered(db, admin):
    verify(db, admin, "org-1", "p1", 16)
    fails(
        db,
        "BILLING_NOT_VERIFIED",
        "admin_quote",
        admin,
        "org-1",
        Jsonb({"kind": "OPEN", "cycle": "MONTH", "object_ids": ["p1", "p9"]}),
    )
    verify(db, admin, "org-1", "p1", 16, version=1, retired=True)
    fails(
        db,
        "BILLING_NOT_VERIFIED",
        "admin_order_create",
        admin,
        "org-1",
        Jsonb(
            {
                "kind": "OPEN",
                "cycle": "MONTH",
                "object_ids": ["p1"],
                "command_id": "c1",
                "actor": "tester",
                "actor_kind": "COMPANY",
            }
        ),
    )


def test_confirm_is_idempotent(db, admin):
    verify(db, admin, "org-1", "p1", 16)
    verify(db, admin, "org-1", "p2", 10)
    order = create(db, admin, "org-1", "OPEN", ["p1", "p2"], "MONTH")
    assert order["status"] == "PENDING"
    assert create(db, admin, "org-1", "OPEN", ["p1", "p2"], "MONTH")["order_id"] == order["order_id"]
    first = confirm(db, admin, order)
    second = confirm(db, admin, order)
    assert first["status"] == second["status"] == "ACTIVE"
    assert first["paid_fen"] == 26000
    assert one(db, "SELECT count(*) FROM billing.payments WHERE order_id=%s", order["order_id"]) == 1
    rows = db.execute(
        "SELECT object_id, count(*) FROM billing.entitlements WHERE order_id=%s AND source='PAID' "
        "GROUP BY object_id ORDER BY object_id",
        (order["order_id"],),
    ).fetchall()
    assert rows == [("p1", 1), ("p2", 1)]
    # 退款同一个 command_id 只记一次；累计不能超过实收
    body = {
        "amount_fen": 10000,
        "drop_object_ids": ["p2"],
        "reason": "减塘",
        "actor": "tester",
        "command_id": "refund-1",
    }
    refunded = call(db, "admin_order_refund", admin, order["order_id"], Jsonb(body))
    again = call(db, "admin_order_refund", admin, order["order_id"], Jsonb(body))
    assert refunded["status"] == again["status"] == "PARTIALLY_REFUNDED"
    assert refunded["refund"]["refund_id"] == again["refund"]["refund_id"]
    assert one(db, "SELECT count(*) FROM billing.refunds WHERE order_id=%s", order["order_id"]) == 1
    assert one(
        db,
        "SELECT revoked_at IS NOT NULL FROM billing.entitlements WHERE order_id=%s AND object_id='p2'",
        order["order_id"],
    )
    fails(
        db,
        "BILLING_CONFLICT",
        "admin_order_refund",
        admin,
        order["order_id"],
        Jsonb({**body, "amount_fen": 16001, "drop_object_ids": [], "command_id": "refund-2"}),
    )


def test_renew_chains_and_keeps_anchor(db, admin):
    year = date.today().year + 2
    # 1 月 31 日开通月付 → 2 月 28 日 24 点
    assert one(
        db,
        "SELECT (billing._end_date(%s::date,1,31) + 1)::timestamp AT TIME ZONE 'Asia/Shanghai'",
        f"{year}-01-31",
    ) == at(f"{year}-03-01T00:00:00+08:00")
    verify(db, admin, "org-1", "p1", 16)
    confirm(db, admin, create(db, admin, "org-1", "OPEN", ["p1"], "MONTH"))
    db.execute(
        "UPDATE billing.tenants SET paid_from=%s, paid_until=%s, anchor_day=31 WHERE tenant_id='org-1'",
        (at(f"{year}-01-31T10:00:00+08:00"), at(f"{year}-03-01T00:00:00+08:00")),
    )
    renew = create(db, admin, "org-1", "RENEW", ["p1"], "MONTH", command="cmd-2")
    assert at(renew["covers_from"]) == at(f"{year}-03-01T00:00:00+08:00")
    assert at(renew["covers_until"]) == at(f"{year}-04-01T00:00:00+08:00")
    confirm(db, admin, renew)
    paid_from, paid_until, anchor = db.execute(
        "SELECT paid_from, paid_until, anchor_day FROM billing.tenants WHERE tenant_id='org-1'"
    ).fetchone()
    assert (paid_from, paid_until, anchor) == (
        at(f"{year}-01-31T10:00:00+08:00"),
        at(f"{year}-04-01T00:00:00+08:00"),
        31,
    )


def test_add_object_prorata(db, admin):
    verify(db, admin, "org-1", "p1", 16)
    opened = create(db, admin, "org-1", "OPEN", ["p1"], "YEAR")
    confirm(db, admin, opened)
    # 造“全期 365 天、还剩 100 天”
    db.execute(
        "UPDATE billing.orders SET covers_from=now()-interval '265 days', "
        "covers_until=now()+interval '100 days' "
        "WHERE order_id=%s",
        (opened["order_id"],),
    )
    db.execute(
        "UPDATE billing.tenants SET paid_from=now()-interval '265 days', "
        "paid_until=now()+interval '100 days' "
        "WHERE tenant_id='org-1'"
    )
    verify(db, admin, "org-1", "p2", 10)
    priced = quote(db, admin, "org-1", "ADD_OBJECT", ["p2"])
    assert (priced["list_fen"], priced["discount_fen"], priced["payable_fen"]) == (27397, 0, 27397)
    added = confirm(db, admin, create(db, admin, "org-1", "ADD_OBJECT", ["p2"], command="cmd-2"))
    assert added["status"] == "ACTIVE"
    assert one(
        db,
        "SELECT ends_at = (SELECT paid_until FROM billing.tenants WHERE tenant_id='org-1') "
        "FROM billing.entitlements WHERE object_id='p2' AND source='PAID'",
    )
    # 对象已有付费权益 → 不能再加塘
    fails(
        db,
        "BILLING_CONFLICT",
        "admin_quote",
        admin,
        "org-1",
        Jsonb({"kind": "ADD_OBJECT", "object_ids": ["p2"]}),
    )
    # 付费期已结束 → 不能建加塘订单
    db.execute(
        "UPDATE billing.tenants SET paid_from=now()-interval '400 days', "
        "paid_until=now()-interval '1 second' "
        "WHERE tenant_id='org-1'"
    )
    verify(db, admin, "org-1", "p3", 5)
    fails(
        db,
        "BILLING_CONFLICT",
        "admin_order_create",
        admin,
        "org-1",
        Jsonb(
            {
                "kind": "ADD_OBJECT",
                "object_ids": ["p3"],
                "command_id": "cmd-3",
                "actor": "tester",
                "actor_kind": "COMPANY",
            }
        ),
    )


def test_best_single_promotion(db, admin):
    db.execute(
        "UPDATE billing.promotions SET enabled=true WHERE promotion_code IN ('FIRST_ORDER','ALL_OBJECTS')"
    )
    verify(db, admin, "org-1", "p1", 16)
    verify(db, admin, "org-1", "p2", 10)
    first = create(db, admin, "org-1", "OPEN", ["p1", "p2"], "MONTH")
    assert (first["list_fen"], first["discount_fen"], first["payable_fen"]) == (26000, 2600, 23400)
    assert first["promotion_code"] == "FIRST_ORDER" and first["promotion_name"] == "首单优惠"
    confirm(db, admin, first)
    second = quote(db, admin, "org-1", "RENEW", ["p1", "p2"], "MONTH")
    assert second["promotion"]["code"] == "ALL_OBJECTS"
    assert second["discount_fen"] == 1300


def test_open_during_gift_starts_after_gift(db, admin):
    verify(db, admin, "org-1", "p1", 16)
    assert grant(db, admin, "OBJECT_DAYS", tenant_id="org-1", object_ids=["p1"], days=10)["affected"] == 1
    gift_end = one(db, "SELECT ends_at FROM billing.entitlements WHERE object_id='p1' AND source='GIFT'")
    assert gift_end == one(
        db, "SELECT ((now() AT TIME ZONE 'Asia/Shanghai')::date + 11)::timestamp AT TIME ZONE 'Asia/Shanghai'"
    )
    priced = quote(db, admin, "org-1", "OPEN", ["p1"], "MONTH")
    assert at(priced["covers_from"]) == gift_end


def test_batch_reset_and_extend(db, admin):
    for tenant in ("org-a", "org-b", "org-c"):
        verify(db, admin, tenant, "p1", 3)
    for n, tenant in enumerate(("org-a", "org-b")):
        grant(db, admin, "OBJECT_DAYS", tenant_id=tenant, object_ids=["p1"], days=10, command=f"gift-{n}")
    db.execute(
        "INSERT INTO billing.week_ledger(system_code,tenant_id,week_start,used_points) "
        "VALUES('IOT','org-a',date_trunc('week', now() AT TIME ZONE 'Asia/Shanghai')::date, 10)"
    )
    reset = grant(db, admin, "RESET", scope="ALL_ACTIVE", command="reset-1")
    assert reset["affected"] == 2
    assert (
        one(db, "SELECT count(*) FROM billing.grants WHERE kind='RESET' AND batch_id=%s", reset["batch_id"])
        == 2
    )
    assert one(db, "SELECT reset_baseline FROM billing.week_ledger WHERE tenant_id='org-a'") == 10
    before = one(db, "SELECT ends_at FROM billing.entitlements WHERE tenant_id='org-a'")
    extend = grant(db, admin, "EXTEND_DAYS", scope="ALL_ACTIVE", command="extend-1", days=5)
    assert grant(db, admin, "EXTEND_DAYS", scope="ALL_ACTIVE", command="extend-1", days=5) == extend
    assert extend["affected"] == 2
    assert one(db, "SELECT ends_at FROM billing.entitlements WHERE tenant_id='org-a'") == before + timedelta(
        days=5
    )
    assert one(db, "SELECT count(DISTINCT batch_id) FROM billing.grants WHERE kind='EXTEND_DAYS'") == 1
    assert one(db, "SELECT count(*) FROM billing.grants WHERE tenant_id='org-c'") == 0


def test_trial_starts_on_first_verification(db, admin):
    db.execute("""UPDATE billing.settings SET value='{"enabled":true,"days":30,"quota_ratio":0.5}'
                  WHERE setting_key='TRIAL'""")
    verify(db, admin, "org-1", "p1", 2)
    source, points, ends = db.execute(
        "SELECT source, weekly_points_per_unit, ends_at FROM billing.entitlements WHERE object_id='p1'"
    ).fetchone()
    assert source == "TRIAL" and str(points) == "23.0769"
    assert ends == one(
        db, "SELECT ((now() AT TIME ZONE 'Asia/Shanghai')::date + 31)::timestamp AT TIME ZONE 'Asia/Shanghai'"
    )
    assert one(db, "SELECT trial_used FROM billing.tenants WHERE tenant_id='org-1'")
    verify(db, admin, "org-1", "p2", 4)
    assert one(db, "SELECT ends_at FROM billing.entitlements WHERE object_id='p2' AND source='TRIAL'") == ends
    assert one(db, "SELECT count(*) FROM billing.grants WHERE kind='TRIAL'") == 1
    detail = call(db, "admin_tenant", admin, "org-1")
    assert detail["status"] == "TRIAL" and detail["entitled_objects"] == 2 and detail["percent"] == 0
    # apply_now 改类别额度时，试用权益仍按试用比例打折
    fish = next(i for i in call(db, "admin_categories", admin)["items"] if i["category_code"] == "FISH")
    body = {
        "name": "养鱼",
        "unit_size": "1",
        "unit_measure": "MU",
        "monthly_price_fen": 1000,
        "multiplier": "1",
        "enabled": True,
        "actor": "tester",
        "weekly_points_per_unit": "60",
        "apply_now": True,
        "expected_version": fish["version"],
    }
    call(db, "admin_category_save", admin, "FISH", Jsonb(body))
    assert (
        str(one(db, "SELECT weekly_points_per_unit FROM billing.entitlements WHERE object_id='p1'"))
        == "30.0000"
    )


def test_trial_decided_only_at_first_verification(db, admin):
    verify(db, admin, "org-1", "p1", 2)  # 试用关着时第一次核定通过：这家公司的试用就此决定（没有）
    assert one(db, "SELECT trial_used FROM billing.tenants WHERE tenant_id='org-1'")
    db.execute("""UPDATE billing.settings SET value='{"enabled":true,"days":30,"quota_ratio":1}'
                  WHERE setting_key='TRIAL'""")
    verify(db, admin, "org-1", "p1", 3, version=1)
    verify(db, admin, "org-1", "p2", 4)
    assert one(db, "SELECT count(*) FROM billing.entitlements WHERE tenant_id='org-1'") == 0
    verify(db, admin, "org-2", "p1", 2)  # 打开之后才第一次核定的公司照常开始试用
    assert one(db, "SELECT source FROM billing.entitlements WHERE tenant_id='org-2'") == "TRIAL"


def test_full_refund_frees_period_for_new_open(db, admin):
    verify(db, admin, "org-1", "p1", 16)
    opened = confirm(db, admin, create(db, admin, "org-1", "OPEN", ["p1"], "MONTH"))
    cut = one(db, "SELECT clock_timestamp()")
    refunded = call(
        db,
        "admin_order_refund",
        admin,
        opened["order_id"],
        Jsonb(
            {
                "amount_fen": opened["paid_fen"],
                "ends_at": cut.isoformat(),
                "reason": "全退",
                "actor": "tester",
                "command_id": "refund-all",
            }
        ),
    )
    assert refunded["status"] == "REFUNDED" and at(refunded["covers_until"]) == cut
    assert one(db, "SELECT paid_until FROM billing.tenants WHERE tenant_id='org-1'") == cut
    again = confirm(db, admin, create(db, admin, "org-1", "OPEN", ["p1"], "MONTH", command="cmd-2"))
    assert again["status"] == "ACTIVE" and at(again["covers_from"]) > cut
    paid_from = one(db, "SELECT paid_from FROM billing.tenants WHERE tenant_id='org-1'")
    assert paid_from == at(again["covers_from"])


def test_category_apply_now_updates_active_entitlements(db, admin):
    verify(db, admin, "org-1", "p1", 16)
    confirm(db, admin, create(db, admin, "org-1", "OPEN", ["p1"], "MONTH"))
    fish = next(i for i in call(db, "admin_categories", admin)["items"] if i["category_code"] == "FISH")
    body = {
        "name": "养鱼",
        "unit_size": "1",
        "unit_measure": "MU",
        "monthly_price_fen": 1000,
        "multiplier": "1",
        "enabled": True,
        "actor": "tester",
    }
    call(
        db,
        "admin_category_save",
        admin,
        "FISH",
        Jsonb({**body, "weekly_points_per_unit": "50", "expected_version": fish["version"]}),
    )
    assert (
        str(one(db, "SELECT weekly_points_per_unit FROM billing.entitlements WHERE object_id='p1'"))
        == "46.1538"
    )
    call(
        db,
        "admin_category_save",
        admin,
        "FISH",
        Jsonb(
            {
                **body,
                "weekly_points_per_unit": "60",
                "expected_version": fish["version"] + 1,
                "apply_now": True,
            }
        ),
    )
    assert (
        str(one(db, "SELECT weekly_points_per_unit FROM billing.entitlements WHERE object_id='p1'"))
        == "60.0000"
    )


def test_pending_order_expires_lazily(db, admin):
    verify(db, admin, "org-1", "p1", 16)
    order = create(db, admin, "org-1", "OPEN", ["p1"], "MONTH")
    # 同一家公司同时只能有一张待确认的开通 / 续费 / 加塘单
    fails(
        db,
        "BILLING_CONFLICT",
        "admin_order_create",
        admin,
        "org-1",
        Jsonb(
            {
                "kind": "OPEN",
                "cycle": "YEAR",
                "object_ids": ["p1"],
                "command_id": "cmd-2",
                "actor": "tester",
                "actor_kind": "COMPANY",
            }
        ),
    )
    db.execute(
        "UPDATE billing.orders SET hold_until=now()-interval '1 hour' WHERE order_id=%s", (order["order_id"],)
    )
    items = call(db, "admin_orders", admin, Jsonb({"tenant_id": "org-1"}))["items"]
    assert [(i["order_id"], i["status"]) for i in items] == [(order["order_id"], "CANCELLED")]
    assert create(db, admin, "org-1", "OPEN", ["p1"], "YEAR", command="cmd-3")["status"] == "PENDING"
