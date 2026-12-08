# ruff: noqa: F811
"""AI 收费第一期 Task 8：迁移 111（拍照识别历史用量 farm.model_usage_records → billing.usage_records）。

只测主流程：3 行历史用量（带塘 / 不带塘 / UNKNOWN 且成本 0）原样导入并标 imported；重跑不多行；
已经由 billing.record_usage 记过的同一调用不被覆盖；不合 billing 字段格式的行跳过并告警；
前置检查与执行角色守卫；回退脚本什么都不删。
前提：本地专用测试库；每个用例一个事务（夹具先执行 110），属主身份造数据，结束回滚。"""

import re
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest
from billing_pg import apply, as_service, billing_db, register  # noqa: F401  （billing_db 是夹具）
from psycopg.types.json import Jsonb

from huahai_iot_farm.local_fixture import LOCAL_IDS, LOCAL_PROFILES, seed_local_fixture

UP = "sql/baseline/next/111_billing_import_kb_history.sql"
DOWN = "sql/baseline/next/rollback/111_billing_import_kb_history_down.sql"
ORG = LOCAL_IDS["organization_id"]
UNIT = LOCAL_IDS["unit_a_id"]
USER = LOCAL_PROFILES["farmer"]
COLUMNS = ("source_id", "attempt_no", "seq", "tenant_id", "object_ids", "model_code", "outcome",
           "input_tokens", "image_tokens", "output_tokens", "input_price", "output_price", "cost_yuan",
           "price_id", "payer", "feature_multiplier", "caller_code", "imported")


def _job(c, unit=None, attempt=1):
    job = uuid4()
    c.execute(
        "INSERT INTO farm.kb_recognition_jobs(job_id,organization_id,created_by,origin,client_job_id,"
        "request_hash,species_key,unit_id,primary_model,fallback_model,attempt_no,model,fallback_reason) "
        "VALUES(%s,%s,%s,'MINIAPP',gen_random_uuid(),'h','fish',%s,'qwen3.8-flash','qwen4-35b-a3b',%s,"
        "CASE WHEN %s=1 THEN 'qwen3.8-flash' ELSE 'qwen4-35b-a3b' END,CASE WHEN %s=2 THEN 'X' END)",
        (job, ORG, USER, unit, attempt, attempt, attempt))
    return job


def _usage(c, job, attempt, model, outcome, tokens, cost, feature="KB_RECOGNITION"):
    c.execute(
        "INSERT INTO farm.model_usage_records(organization_id,actor_id,feature_code,source_id,attempt_no,"
        "provider,model,outcome,input_tokens,image_tokens,output_tokens,input_price,output_price,cost_yuan,"
        "created_at) VALUES(%s,%s,%s,%s,%s,'bailian',%s,%s,%s,%s,%s,0.8,2.7,%s,'2026-12-01T08:00:00Z')",
        (ORG, USER, feature, job, attempt, model, outcome, *tokens, cost))


def _imported(c, ids):
    """只看本用例造的调用：库里可能已有别的用例真提交的用量行。"""
    names = ",".join(COLUMNS)
    rows = c.execute(f"SELECT {names} FROM billing.usage_records WHERE source_id = ANY(%s) "
                     "ORDER BY source_id,attempt_no", (list(ids),)).fetchall()
    return [dict(zip(COLUMNS, row, strict=True)) for row in rows]


def _source(c, ids):
    rows = c.execute(
        "SELECT source_id::text,attempt_no,input_price,output_price,cost_yuan,input_tokens,image_tokens,"
        "output_tokens,outcome,model FROM farm.model_usage_records WHERE feature_code='KB_RECOGNITION' "
        "AND model !~ ' ' AND source_id::text = ANY(%s) ORDER BY source_id,attempt_no",
        (list(ids),)).fetchall()
    return [tuple(r) for r in rows]


@pytest.fixture
def scene(billing_db):
    seed_local_fixture(billing_db)
    with_unit, without_unit = _job(billing_db, unit=UNIT, attempt=2), _job(billing_db)
    _usage(billing_db, with_unit, 1, "qwen3.8-flash", "FAILED", (None, None, None), None)
    _usage(billing_db, with_unit, 2, "qwen4-35b-a3b", "SUCCEEDED", (1000, 600, 200), Decimal("0.001340"))
    _usage(billing_db, without_unit, 1, "qwen3.8-flash", "UNKNOWN", (None, None, None), Decimal("0"))
    # 别的功能的行不导入
    _usage(billing_db, uuid4(), 1, "qwen3.8-flash", "SUCCEEDED", (1, 1, 1), Decimal("0.1"),
           feature="OTHER_FEATURE")
    ids = [str(with_unit), str(without_unit)]
    return billing_db, str(with_unit), str(without_unit), ids


def test_import_copies_history_and_reruns_without_new_rows(scene):
    c, with_unit, without_unit, ids = scene
    apply(c, UP)
    rows = _imported(c, ids)
    assert len(rows) == 3
    assert all(r["imported"] and r["caller_code"] == "migration-111" and r["seq"] == 1
               and r["price_id"] is None and r["tenant_id"] == ORG
               and (r["payer"], r["feature_multiplier"]) == ("TENANT", Decimal("1.000")) for r in rows)
    # 成本、单价、token、结果、模型与原表逐行相等
    assert [(r["source_id"], r["attempt_no"], r["input_price"], r["output_price"], r["cost_yuan"],
             r["input_tokens"], r["image_tokens"], r["output_tokens"], r["outcome"], r["model_code"])
            for r in rows] == _source(c, ids)
    objects = {(r["source_id"], r["attempt_no"]): r["object_ids"] for r in rows}
    assert objects == {(with_unit, 1): [UNIT], (with_unit, 2): [UNIT], (without_unit, 1): []}
    unknown = next(r for r in rows if r["source_id"] == without_unit)
    assert (unknown["outcome"], unknown["cost_yuan"]) == ("UNKNOWN", Decimal("0"))
    apply(c, UP)
    assert len(_imported(c, ids)) == 3


def test_import_keeps_rows_already_recorded_live(scene):
    c, with_unit, _, ids = scene
    token = register(c, "t-meter", "METER")
    as_service(c)
    live = c.execute("SELECT billing.record_usage(%s,%s)", (token, Jsonb({
        "system": "IOT", "feature": "KB_RECOGNITION", "source_id": with_unit, "attempt": 2, "seq": 1,
        "tenant_id": ORG, "object_ids": [UNIT], "model": "qwen4-35b-a3b", "outcome": "SUCCEEDED",
        "input_tokens": 1000000, "output_tokens": 0}))).fetchone()[0]
    assert live["recorded"] is True
    c.execute("RESET ROLE")
    apply(c, UP)
    rows = _imported(c, ids)
    assert len(rows) == 3
    kept = next(r for r in rows if (r["source_id"], r["attempt_no"]) == (with_unit, 2))
    assert (kept["imported"], kept["caller_code"], kept["input_tokens"]) == (False, "t-meter", 1000000)


def test_rows_outside_billing_formats_are_skipped_with_warning(scene):
    c, _, _, ids = scene
    bad = _job(c)
    _usage(c, bad, 1, "bad model/name", "SUCCEEDED", (1, 1, 1), Decimal("0.5"))
    notices = []
    c.add_notice_handler(lambda d: notices.append(d.message_primary))
    apply(c, UP)
    assert len(_imported(c, ids)) == 3
    assert not _imported(c, [str(bad)])
    # 库里可能还有别的用例留下、未导入的历史行，所以不核对确切行数
    assert any("跳过" in n and str(bad) in n for n in notices)
    assert any(re.search(r"新导入 \d+ 行", n) for n in notices)


def test_prechecks_and_role_guard(scene):
    c, _, _, _ = scene
    with pytest.raises(psycopg.Error) as caught, c.transaction():
        c.execute("ALTER TABLE billing.usage_records RENAME TO usage_records_moved")
        apply(c, UP)
    assert "111" in str(caught.value) and "110" in str(caught.value)
    c.execute("CREATE ROLE huahai_t8_no_bypass NOLOGIN")
    with pytest.raises(psycopg.Error) as caught, c.transaction():
        c.execute("SET LOCAL ROLE huahai_t8_no_bypass")
        apply(c, UP)
    assert "行级安全" in str(caught.value)


def test_down_keeps_imported_rows(scene):
    c, _, _, ids = scene
    apply(c, UP)
    notices = []
    c.add_notice_handler(lambda d: notices.append(d.message_primary))
    apply(c, DOWN)
    assert len(_imported(c, ids)) == 3
    assert any("imported" in n for n in notices)
