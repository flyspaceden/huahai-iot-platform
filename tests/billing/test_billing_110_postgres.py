# ruff: noqa: F811
"""AI 收费第一期 Task 1：迁移 110（billing 区、表、函数、初始数据）。

只测主流程、权限和计划“Review Focus”列的场景：放行恒为 METER_ONLY、同一笔用量只记一次、
没登记的模型/功能照记且成本为空、改价不动旧用量且分档上限落在本档、按北京日汇总与未回报、
只追加表不能改删、迁移可重跑、有数据时拒绝回退。
前提：本地专用测试库；每个用例一个事务、以 huahai_billing_service 身份调函数，结束回滚。"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg
import pytest
from billing_pg import apply, as_service, billing_db, register  # noqa: F401  （billing_db 是夹具）
from psycopg.types.json import Jsonb

DOWN = "sql/baseline/next/rollback/110_billing_core_down.sql"
BEIJING = timezone(timedelta(hours=8))


def call(c, fn, *args):
    marks = ",".join(["%s"] * len(args))
    return c.execute(f"SELECT billing.{fn}({marks}) AS value", args).fetchone()[0]


def fails(c, reason, fn, *args):
    with pytest.raises(psycopg.Error) as caught, c.transaction():
        call(c, fn, *args)
    assert reason in str(caught.value)


BASE = {"system": "IOT", "feature": "KB_RECOGNITION", "source_id": "job-1", "attempt": 1, "seq": 1,
        "tenant_id": "org-1", "object_ids": ["unit-1"], "model": "qwen3.8-flash"}


def usage(**changes):
    return Jsonb({**BASE, "outcome": "SUCCEEDED", **changes})


def test_authorize_always_allows_and_is_repeatable(billing_db):
    token = register(billing_db, "t-meter", "METER")
    as_service(billing_db)
    for _ in range(2):
        assert call(billing_db, "authorize", token, Jsonb(BASE)) == {
            "allowed": True, "mode": "METER_ONLY", "reason": None}


def test_record_usage_is_idempotent(billing_db):
    token = register(billing_db, "t-meter", "METER")
    as_service(billing_db)
    body = {**BASE, "outcome": "SUCCEEDED", "input_tokens": 1000000, "output_tokens": 1000000}
    assert call(billing_db, "record_usage", token, Jsonb(body)) == {
        "recorded": True, "cost_yuan": "3.500000", "priced": True}
    assert call(billing_db, "record_usage", token, Jsonb({**body, "output_tokens": 5})) == {
        "recorded": False, "cost_yuan": "3.500000", "priced": True}


def test_unpriced_model_and_unknown_feature_are_recorded_with_null_cost(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    admin = register(billing_db, "t-admin", "ADMIN")
    as_service(billing_db)
    body = usage(model="never-priced-model", feature="NEW_THING", input_tokens=10, output_tokens=10)
    assert call(billing_db, "record_usage", meter, body) == {
        "recorded": True, "cost_yuan": None, "priced": False}
    models = call(billing_db, "admin_models", admin)
    assert [u["model_code"] for u in models["unregistered"]] == ["never-priced-model"]
    assert models["unregistered"][0]["calls"] == 1
    flash = next(m for m in models["items"] if m["model_code"] == "qwen3.8-flash")
    assert flash["price"]["tiers"] == [{"up_to_input_tokens": None, "input": "0.8", "output": "2.7"}]
    features = call(billing_db, "admin_features", admin)
    assert [(u["system"], u["feature_code"]) for u in features["unregistered"]] == [("IOT", "NEW_THING")]
    assert len(features["items"]) == 9  # 110 登记 8 个，151 加进出库拍单识别


def test_price_change_keeps_history_and_tier_boundary(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    admin = register(billing_db, "t-admin", "ADMIN")
    as_service(billing_db)
    model = {"provider": "bailian", "meter_kind": "TOKEN", "display_name": "分档测试", "actor": "tester",
             "tiers": [{"up_to_input_tokens": 32000, "input": "2", "output": "8"},
                       {"up_to_input_tokens": None, "input": "4", "output": "16"}]}
    call(billing_db, "admin_model_save", admin, "tier-test-model", Jsonb(model))
    row = usage(model="tier-test-model", input_tokens=32000, output_tokens=0, source_id="a")
    assert call(billing_db, "record_usage", meter, row)["cost_yuan"] == "0.064000"
    row = usage(model="tier-test-model", input_tokens=32001, output_tokens=0, source_id="b")
    assert call(billing_db, "record_usage", meter, row)["cost_yuan"] == "0.128004"
    model["tiers"] = [{"up_to_input_tokens": None, "input": "10", "output": "10"}]
    call(billing_db, "admin_model_save", admin, "tier-test-model", Jsonb(model))
    row = usage(model="tier-test-model", input_tokens=1000, output_tokens=1000, source_id="c")
    assert call(billing_db, "record_usage", meter, row)["cost_yuan"] == "0.020000"
    billing_db.execute("RESET ROLE")
    prices = dict(billing_db.execute(
        "SELECT source_id,input_price FROM billing.usage_records WHERE model_code='tier-test-model'"
    ).fetchall())
    assert prices == {"a": Decimal("2"), "b": Decimal("4"), "c": Decimal("10")}
    assert billing_db.execute(
        "SELECT count(*) FROM billing.model_prices WHERE model_code='tier-test-model'").fetchone()[0] == 2
    assert billing_db.execute(
        "SELECT count(*) FROM billing.change_log WHERE entity_key='tier-test-model' AND actor='tester'"
    ).fetchone()[0] == 2
    as_service(billing_db)
    bad = {**model, "tiers": [{"up_to_input_tokens": 9, "input": "1", "output": "1"}]}
    fails(billing_db, "BILLING_REQUEST_INVALID", "admin_model_save", admin, "tier-test-model", Jsonb(bad))
    bad["tiers"] = [{"up_to_input_tokens": 9, "input": "1", "output": "1"},
                    {"up_to_input_tokens": 5, "input": "1", "output": "1"},
                    {"up_to_input_tokens": None, "input": "1", "output": "1"}]
    fails(billing_db, "BILLING_REQUEST_INVALID", "admin_model_save", admin, "tier-test-model", Jsonb(bad))
    bad["tiers"] = [{"up_to_input_tokens": None, "input": "100001", "output": "1"}]
    fails(billing_db, "BILLING_REQUEST_INVALID", "admin_model_save", admin, "tier-test-model", Jsonb(bad))


def test_non_token_models(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    admin = register(billing_db, "t-admin", "ADMIN")
    as_service(billing_db)
    call(billing_db, "admin_model_save", admin, "koi-rank-test", Jsonb(
        {"provider": "local", "meter_kind": "SECOND", "display_name": "评分测试", "unit_price": "0.0005",
         "actor": "tester"}))
    row = usage(model="koi-rank-test", feature="KOI_SCORING", seconds=12, source_id="s1")
    assert call(billing_db, "record_usage", meter, row) == {
        "recorded": True, "cost_yuan": "0.006000", "priced": True}
    row = usage(model="koi-rank-test", feature="KOI_SCORING", seconds=None, source_id="s2")
    assert call(billing_db, "record_usage", meter, row)["cost_yuan"] is None


def test_unpriced_calls_counts_only_calls_without_price(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    admin = register(billing_db, "t-admin", "ADMIN")
    # 导入的历史行：没有 price_id、但有真实成本，调用方也不是登记过的（不受外键限制）→ 不算未登记
    billing_db.execute(
        "INSERT INTO billing.usage_records(system_code,feature_code,source_id,attempt_no,seq,tenant_id,"
        "model_code,outcome,seconds,payer,cost_yuan,occurred_at,caller_code,imported) "
        "VALUES('IOT','KOI_SCORING','old',1,1,'org-unp','koi-rank-test','SUCCEEDED',10,'TENANT',1,"
        "clock_timestamp(),'migration-test',true)")
    as_service(billing_db)
    call(billing_db, "admin_model_save", admin, "koi-rank-test", Jsonb(
        {"provider": "local", "meter_kind": "SECOND", "display_name": "评分测试", "unit_price": "0.0005",
         "actor": "tester"}))
    # 有价格的模型、失败且没用量：成本照旧为空，但不算未登记
    row = usage(model="koi-rank-test", feature="KOI_SCORING", tenant_id="org-unp", outcome="FAILED",
                seconds=None, source_id="n")
    assert call(billing_db, "record_usage", meter, row) == {
        "recorded": True, "cost_yuan": None, "priced": True}
    # 没有价格的模型：算未登记
    row = usage(model="never-priced-model", feature="KOI_SCORING", tenant_id="org-unp", seconds=3,
                source_id="u")
    assert call(billing_db, "record_usage", meter, row)["priced"] is False
    today = datetime.now(BEIJING).date().isoformat()
    rows = call(billing_db, "admin_usage_summary", admin, Jsonb(
        {"from": today, "to": today, "tenant_id": "org-unp"}))["rows"]
    assert sorted((r["model_code"], r["outcome"], r["calls"], r["unpriced_calls"], r["cost_yuan"])
                  for r in rows) == [
        ("koi-rank-test", "FAILED", 1, 0, None),
        ("koi-rank-test", "SUCCEEDED", 1, 0, "1.000000"),
        ("never-priced-model", "SUCCEEDED", 1, 1, None)]


def test_caller_rules(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    admin = register(billing_db, "t-admin", "ADMIN")
    as_service(billing_db)
    fails(billing_db, "BILLING_UNAUTHORIZED", "authorize", "0" * 64, Jsonb(BASE))
    # 记账令牌不能调管理接口
    fails(billing_db, "BILLING_SCOPE_FORBIDDEN", "admin_models", meter)
    fails(billing_db, "BILLING_SCOPE_FORBIDDEN", "admin_features", meter)
    fails(billing_db, "BILLING_SCOPE_FORBIDDEN", "admin_usage_summary", meter, Jsonb({}))
    fails(billing_db, "BILLING_SCOPE_FORBIDDEN", "admin_usage_records", meter, Jsonb({}))
    # 管理令牌不能放行、不能记用量
    fails(billing_db, "BILLING_SCOPE_FORBIDDEN", "authorize", admin, Jsonb(BASE))
    fails(billing_db, "BILLING_SCOPE_FORBIDDEN", "record_usage", admin, usage(source_id="by-admin"))
    fails(billing_db, "BILLING_SCOPE_FORBIDDEN", "authorize", meter, Jsonb({**BASE, "system": "OTHER"}))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), billing_db.transaction():
        call(billing_db, "register_caller", "x", "IOT", "ADMIN", "1" * 64)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), billing_db.transaction():
        billing_db.execute("SELECT * FROM billing.usage_records")


def test_invalid_requests_are_rejected(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    as_service(billing_db)
    for bad in (usage(input_tokens=-1), usage(source_id="job 1"),
                usage(object_ids=[f"u{i}" for i in range(201)]), usage(outcome="OK")):
        fails(billing_db, "BILLING_REQUEST_INVALID", "record_usage", meter, bad)
    assert call(billing_db, "record_usage", meter, usage(tenant_id=None, object_ids=[]))["recorded"] is True


def test_summary_groups_by_beijing_day_and_lists_unreported(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    admin = register(billing_db, "t-admin", "ADMIN")
    billing_db.execute(
        "INSERT INTO billing.authorizations(system_code,feature_code,source_id,attempt_no,seq,tenant_id,"
        "object_ids,model_code,caller_code,created_at) VALUES('IOT','POND_MAP','stale',1,1,'org-sum','{}',"
        "'qwen3.8-flash','t-meter',clock_timestamp()-interval '20 minutes')")
    as_service(billing_db)
    for source, at in (("d1", "2026-12-07T15:59:00Z"), ("d2", "2026-12-07T16:01:00Z")):
        call(billing_db, "record_usage", meter, usage(
            source_id=source, tenant_id="org-sum", occurred_at=at, input_tokens=1000000, output_tokens=0))
    call(billing_db, "authorize", meter, Jsonb({**BASE, "source_id": "fresh", "tenant_id": "org-sum"}))
    summary = call(billing_db, "admin_usage_summary", admin, Jsonb(
        {"from": "2026-12-07", "to": "2026-12-08", "tenant_id": "org-sum"}))
    assert [(r["day"], r["calls"], r["cost_yuan"]) for r in summary["rows"]] == [
        ("2026-12-07", 1, "0.800000"), ("2026-12-08", 1, "0.800000")]
    assert summary["truncated"] is False
    today = datetime.now(BEIJING).date().isoformat()
    unreported = call(billing_db, "admin_usage_summary", admin, Jsonb(
        {"from": today, "to": today, "tenant_id": "org-sum"}))["unreported"]
    assert unreported == [{"day": today, "tenant_id": "org-sum", "feature_code": "POND_MAP",
                           "model_code": "qwen3.8-flash", "calls": 1}]
    records = call(billing_db, "admin_usage_records", admin, Jsonb(
        {"from": "2026-12-07", "to": "2026-12-08", "tenant_id": "org-sum", "limit": 1}))
    assert [r["source_id"] for r in records["items"]] == ["d2"] and records["next_before"]
    page = call(billing_db, "admin_usage_records", admin, Jsonb(
        {"from": "2026-12-07", "to": "2026-12-08", "tenant_id": "org-sum", "before": records["next_before"]}))
    assert [r["source_id"] for r in page["items"]] == ["d1"] and page["next_before"] is None


def test_history_tables_are_append_only(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    as_service(billing_db)
    call(billing_db, "record_usage", meter, usage())
    billing_db.execute("RESET ROLE")
    for statement in ("UPDATE billing.usage_records SET imported=true",
                      "DELETE FROM billing.model_prices WHERE model_code='qwen3.8-flash'"):
        with pytest.raises(psycopg.Error), billing_db.transaction():
            billing_db.execute(statement)


def test_migration_reruns_and_down_refuses_with_data(billing_db):
    meter = register(billing_db, "t-meter", "METER")
    apply(billing_db, "sql/baseline/next/110_billing_core.sql")
    assert billing_db.execute("SELECT count(*) FROM billing.model_prices").fetchone()[0] == 1
    as_service(billing_db)
    call(billing_db, "record_usage", meter, usage())
    billing_db.execute("RESET ROLE")
    with pytest.raises(psycopg.Error), billing_db.transaction():
        apply(billing_db, DOWN)
    billing_db.rollback()
    apply(billing_db, "sql/baseline/next/110_billing_core.sql")
    billing_db.execute("TRUNCATE billing.usage_records, billing.authorizations")
    apply(billing_db, DOWN)
    assert billing_db.execute("SELECT to_regnamespace('billing')").fetchone()[0] is None
