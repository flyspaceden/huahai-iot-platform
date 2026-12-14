# ruff: noqa: F811
"""AI 收费第二期 Task 1：迁移 113（开通与额度的表、参数、类别、优惠活动）。

只测主流程和权限：单元数换算、种子与运行角色无表权限、类别保存自动算每周额度并做乐观锁、
改总开关必须带原因、放行记录接受 DENY、回退恢复 110 的写法且可再执行 113。
前提：本地专用测试库；每个用例一个事务（夹具先执行 110，这里再执行 113），结束回滚。"""

from decimal import Decimal

import psycopg
import pytest
from billing_pg import apply, as_service, billing_db, register  # noqa: F401  （billing_db 是夹具）
from psycopg.types.json import Jsonb

UP = "sql/baseline/next/113_billing_entitlement_tables.sql"
DOWN = "sql/baseline/next/rollback/113_billing_entitlement_tables_down.sql"


def call(c, fn, *args):
    marks = ",".join(["%s"] * len(args))
    return c.execute(f"SELECT billing.{fn}({marks}) AS value", args).fetchone()[0]


def fails(c, reason, fn, *args):
    with pytest.raises(psycopg.Error) as caught, c.transaction():
        call(c, fn, *args)
    assert reason in str(caught.value)


@pytest.fixture
def db(billing_db):
    apply(billing_db, UP)
    return billing_db


def test_units_examples(db):
    for args, expected in (((5.2, "MU", 1, "MU"), 6), ((150, "SQM", 100, "SQM"), 2),
                           ((3, "MU", 5, "MU"), 1), ((0.1, "HA", 1, "MU"), 2)):
        got = db.execute("SELECT billing._units(%s::numeric,%s,%s::numeric,%s)",
                         (str(args[0]), args[1], str(args[2]), args[3])).fetchone()[0]
        assert got == expected, args


def test_seed_and_runtime_role(db):
    admin = register(db, "t-admin", "ADMIN")
    meter = register(db, "t-meter", "METER")
    assert db.execute("SELECT value FROM billing.settings WHERE setting_key='ENFORCEMENT_MODE'"
                      ).fetchone()[0] == "METER_ONLY"
    assert db.execute("SELECT count(*) FROM billing.categories WHERE system_code='IOT'").fetchone()[0] == 4
    assert db.execute("SELECT count(*) FROM billing.promotions WHERE system_code='IOT' AND NOT enabled"
                      ).fetchone()[0] == 3
    as_service(db)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
        db.execute("SELECT * FROM billing.settings")
    items = {i["key"]: i["value"] for i in call(db, "admin_settings", admin)["items"]}
    assert items["ENFORCEMENT_MODE"] == "METER_ONLY"
    assert items["FIRST_EXHAUST_BONUS"] == {"enabled": True, "ratio": 0.5}
    fails(db, "BILLING_SCOPE_FORBIDDEN", "admin_settings", meter)
    assert len(call(db, "admin_categories", admin)["items"]) == 4
    assert len(call(db, "admin_promotions", admin)["items"]) == 3


def test_category_save_computes_weekly_points_and_versions(db):
    admin = register(db, "t-admin", "ADMIN")
    as_service(db)
    fish = next(i for i in call(db, "admin_categories", admin)["items"] if i["category_code"] == "FISH")
    body = {"name": "养鱼", "unit_size": "1", "unit_measure": "MU", "monthly_price_fen": 1000,
            "multiplier": "1", "enabled": True, "expected_version": fish["version"], "actor": "tester"}
    saved = call(db, "admin_category_save", admin, "FISH", Jsonb(body))
    assert round(Decimal(saved["weekly_points_per_unit"]), 4) == Decimal("46.1538")
    assert saved["version"] == fish["version"] + 1
    fails(db, "BILLING_CONFLICT", "admin_category_save", admin, "FISH", Jsonb(body))
    # 种子本来就是 46.1538；换个月价确认真的是按请求自动算的
    saved = call(db, "admin_category_save", admin, "FISH",
                 Jsonb({**body, "monthly_price_fen": 49000, "expected_version": saved["version"]}))
    assert Decimal(saved["weekly_points_per_unit"]) == Decimal("2261.5385")
    # 新建用 expected_version=0；已存在再新建 → BILLING_CONFLICT
    new = {**body, "name": "测试类别", "expected_version": 0}
    assert call(db, "admin_category_save", admin, "TEST_CAT", Jsonb(new))["version"] == 1
    fails(db, "BILLING_CONFLICT", "admin_category_save", admin, "TEST_CAT", Jsonb(new))
    db.execute("RESET ROLE")
    assert db.execute("SELECT count(*) FROM billing.change_log WHERE entity='CATEGORY' AND actor='tester'"
                      ).fetchone()[0] == 3


def test_mode_change_requires_reason(db):
    admin = register(db, "t-admin", "ADMIN")
    as_service(db)
    fails(db, "BILLING_REQUEST_INVALID", "admin_setting_save", admin, "ENFORCEMENT_MODE",
          Jsonb({"value": "OBSERVE", "actor": "tester"}))
    fails(db, "BILLING_REQUEST_INVALID", "admin_setting_save", admin, "ENFORCEMENT_MODE",
          Jsonb({"value": "BLOCK", "reason": "试", "actor": "tester"}))
    fails(db, "BILLING_REQUEST_INVALID", "admin_setting_save", admin, "NO_SUCH_KEY",
          Jsonb({"value": 1, "actor": "tester"}))
    saved = call(db, "admin_setting_save", admin, "ENFORCEMENT_MODE",
                 Jsonb({"value": "OBSERVE", "reason": "核定完成，先观察", "actor": "tester"}))
    assert saved["value"] == "OBSERVE"
    db.execute("RESET ROLE")
    assert db.execute("SELECT value FROM billing.settings WHERE setting_key='ENFORCEMENT_MODE'"
                      ).fetchone()[0] == "OBSERVE"
    assert db.execute("SELECT count(*) FROM billing.change_log WHERE entity='SETTING'").fetchone()[0] == 1


def test_authorizations_accept_deny(db):
    db.execute(
        "INSERT INTO billing.authorizations(system_code,feature_code,source_id,attempt_no,seq,tenant_id,"
        "model_code,caller_code,decision,mode,reason,would_deny,denied_objects) "
        "VALUES('IOT','KB_RECOGNITION','deny-1',1,1,'org-1','qwen3.8-flash','t-meter','DENY','ENFORCE',"
        "'NOT_ENTITLED',NULL,'{unit-1}')")
    assert db.execute("SELECT decision FROM billing.authorizations WHERE source_id='deny-1'"
                      ).fetchone()[0] == "DENY"


def test_rollback_restores_110(db):
    apply(db, UP)  # 可重复执行
    apply(db, DOWN)
    definition = db.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='authorizations_decision_check'"
    ).fetchone()[0]
    assert "decision = 'ALLOW'" in definition and "DENY" not in definition
    for table in ("settings", "categories", "orders", "entitlements", "week_ledger"):
        assert db.execute("SELECT to_regclass(%s)", (f"billing.{table}",)).fetchone()[0] is None
    assert db.execute(
        "SELECT count(*) FROM information_schema.columns WHERE table_schema='billing' "
        "AND table_name='usage_records' AND column_name='points'").fetchone()[0] == 0
    apply(db, UP)
    assert db.execute("SELECT count(*) FROM billing.categories").fetchone()[0] == 4


def test_rollback_refuses_with_business_data(db):
    db.execute("INSERT INTO billing.objects(system_code,tenant_id,object_id,display_name,category_code,"
               "area_value,area_unit,units,verified_by) "
               "VALUES('IOT','org-1','unit-1','一号塘','FISH',16,'MU',16,'tester')")
    with pytest.raises(psycopg.Error) as caught, db.transaction():
        apply(db, DOWN)
    assert caught.value.sqlstate == "55000"
    assert db.execute("SELECT to_regclass('billing.objects')").fetchone()[0] is not None
