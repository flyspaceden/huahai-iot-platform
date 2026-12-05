"""AI 拍照识别 Task 2：迁移 092（认领、状态迁移、用量写入、导出读取）。

前提：本地专用测试库（.local/farm-dev/owner-dsn）。模块开始时 owner 自动提交连接依次执行
090（保证表存在，可重复执行）、092_down、092、092（验证可重复执行）；
每个数据用例在一个事务里用 owner 建数据、`SET LOCAL ROLE huahai_farm_runtime` 调函数、结束回滚。
只测主要约定。"""

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_kb_recognition_090_postgres import FALLBACK, PRIMARY, _create
from test_member_adjustments_postgres import DSN_FILE, add_member
from test_member_adjustments_postgres import database as tx_database

ROOT = Path(__file__).resolve().parents[2]
UP_090 = ROOT / "sql/baseline/next/090_kb_recognition.sql"
UP = ROOT / "sql/baseline/next/092_kb_recognition_queue.sql"
DOWN = ROOT / "sql/baseline/next/rollback/092_kb_recognition_queue_down.sql"
PRICED = [PRIMARY, FALLBACK]
CONFLICT = "KB_RECOGNITION_LEASE_CONFLICT"
RESULT = {
    "outcome": "NO_MATCH",
    "image_kind": "PHONE_PHOTO",
    "image_clear": True,
    "candidates": [],
    "no_match_reason": "库里没有",
}
USAGE = {"input_tokens": 1000, "image_tokens": 600, "output_tokens": 200}
NULL_USAGE = {"input_tokens": None, "image_tokens": None, "output_tokens": None}


@pytest.fixture(scope="module", autouse=True)
def migrated():
    if not DSN_FILE.exists():
        pytest.skip("未起本机专用测试库")
    dsn = DSN_FILE.read_text().strip()
    with psycopg.connect(dsn, autocommit=True) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        c.execute(UP_090.read_text())
        c.execute(DOWN.read_text())
        c.execute(UP.read_text())
        c.execute(UP.read_text())


@pytest.fixture
def c():
    with tx_database() as connection:
        yield connection


def _asset(c, user):
    c.execute("RESET ROLE")
    return c.execute(
        "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,object_key,sha256,"
        "content_type,byte_size,upload_state,upload_purpose) "
        "SELECT organization_id,%s,gen_random_uuid(),'kb/test',%s,'image/jpeg',1000,'VERIFIED',"
        "'KB_RECOGNITION' FROM farm.company_memberships WHERE user_id=%s RETURNING asset_id",
        (user, uuid4().hex + uuid4().hex, user),
    ).fetchone()["asset_id"]


def _job(c, *, images=1, fallback=FALLBACK, age_minutes=0, user=None):
    """建一条 QUEUED 任务；age_minutes 越大 created_at 越早（同一事务里 now() 都相同，靠它排序）。"""
    if user is None:
        user, _ = add_member(c, "FARMER")
    job = _create(c, user, [_asset(c, user) for _ in range(images)], fallback=fallback)["job_id"]
    c.execute("RESET ROLE")
    c.execute(
        "UPDATE farm.kb_recognition_jobs SET created_at=now()-make_interval(mins=>%s) WHERE job_id=%s",
        (age_minutes + 10000, job),
    )
    return job


def _runtime(c):
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")


def _claim(c, priced=PRICED):
    _runtime(c)
    return c.execute("SELECT farm.kb_recognition_claim(%s) AS r", (priced,)).fetchone()["r"]


def _claim_job(c, job, priced=PRICED):
    claimed = _claim(c, priced)
    assert claimed and claimed["job_id"] == str(job)
    return claimed


def _op(c, job, token, operation, body=None):
    _runtime(c)
    return c.execute(
        "SELECT farm.kb_recognition_transition(%s,%s,%s,%s) AS r", (job, token, operation, Jsonb(body or {}))
    ).fetchone()["r"]


def _fails(c, code, call):
    with pytest.raises(psycopg.Error) as error, c.transaction():
        call()
    assert f"HUAI_REASON:{code}" in str(error.value)


def _started(c, job, token, input_price=0.8, output_price=2.7):
    return _op(
        c,
        job,
        token,
        "STARTED",
        {
            "provider": "bailian",
            "prompt_version": "kb-recognition-v1",
            "knowledge_version": "k1",
            "input_price": input_price,
            "output_price": output_price,
        },
    )


def _row(c, job):
    c.execute("RESET ROLE")
    return c.execute("SELECT * FROM farm.kb_recognition_jobs WHERE job_id=%s", (job,)).fetchone()


def _usage(c, job):
    c.execute("RESET ROLE")
    return c.execute(
        "SELECT * FROM farm.model_usage_records WHERE feature_code='KB_RECOGNITION' AND source_id=%s "
        "ORDER BY attempt_no",
        (job,),
    ).fetchall()


def _expire(c, job):
    c.execute("RESET ROLE")
    c.execute(
        "UPDATE farm.kb_recognition_jobs SET lease_until=clock_timestamp()-interval '1 second' "
        "WHERE job_id=%s",
        (job,),
    )


def _assert_usage_invariant(c, job):
    """每次写过 STARTED 的尝试恰好一条用量；最多 2 条且模型不同。"""
    row, usage = _row(c, job), _usage(c, job)
    second_started = any(u["attempt_no"] == 2 for u in usage)
    assert len(usage) == int(row["primary_called"]) + int(row["attempt_no"] == 2 and second_started)
    assert len(usage) <= 2 and len({u["model"] for u in usage}) == len(usage)


def test_claim_takes_oldest_queued_and_sets_lease(c):
    _job(c, age_minutes=1)
    older = _job(c, images=2, age_minutes=5)
    claimed = _claim_job(c, older)
    assert claimed["state"] == "RUNNING" and claimed["attempts"] == 1 and claimed["lease_token"]
    assert [i["position"] for i in claimed["images"]] == [1, 2]
    assert set(claimed["images"][0]) == {"position", "asset_id", "sha256", "content_type"}
    c.execute("RESET ROLE")
    seconds = c.execute(
        "SELECT extract(epoch FROM lease_until-clock_timestamp()) AS s FROM farm.kb_recognition_jobs "
        "WHERE job_id=%s",
        (older,),
    ).fetchone()["s"]
    assert 80 < seconds <= 90


def test_started_then_succeeded_writes_exactly_one_usage_with_cost(c):
    job = _job(c)
    token = _claim_job(c, job)["lease_token"]
    started = _started(c, job, token)
    assert started["primary_called"] is True and started["attempt_started_at"]
    done = _op(
        c,
        job,
        token,
        "SUCCEEDED",
        {"result": RESULT, "image_kind": "PHONE_PHOTO", "image_clear": True, "usage": USAGE},
    )
    assert done["state"] == "SUCCEEDED" and done["finished_at"] and done["result"] == RESULT
    usage = _usage(c, job)
    assert len(usage) == 1 and usage[0]["outcome"] == "SUCCEEDED" and usage[0]["attempt_no"] == 1
    assert usage[0]["cost_yuan"] == Decimal("0.001340") and usage[0]["model"] == PRIMARY
    assert usage[0]["image_tokens"] == 600 and usage[0]["actor_id"] == _row(c, job)["created_by"]
    _fails(c, CONFLICT, lambda: _op(c, job, token, "SUCCEEDED", {"result": RESULT, "usage": USAGE}))
    assert len(_usage(c, job)) == 1
    _assert_usage_invariant(c, job)


def test_failed_before_attempt_writes_no_usage(c):
    job = _job(c)
    token = _claim_job(c, job)["lease_token"]
    done = _op(c, job, token, "FAILED_BEFORE_ATTEMPT", {"error_code": "KB_RECOGNITION_PERMISSION_CHANGED"})
    assert (
        done["state"] == "FAILED_BEFORE_ATTEMPT" and done["error_code"] == "KB_RECOGNITION_PERMISSION_CHANGED"
    )
    assert _usage(c, job) == []
    other = _job(c)
    token = _claim_job(c, other)["lease_token"]
    _started(c, other, token)
    _fails(
        c,
        CONFLICT,
        lambda: _op(
            c, other, token, "FAILED_BEFORE_ATTEMPT", {"error_code": "KB_RECOGNITION_PERMISSION_CHANGED"}
        ),
    )
    assert _usage(c, other) == []


def test_unknown_after_start_records_usage_outcome_and_null_cost(c):
    job = _job(c)
    token = _claim_job(c, job)["lease_token"]
    _started(c, job, token)
    done = _op(
        c,
        job,
        token,
        "UNKNOWN",
        {"error_code": "KB_RECOGNITION_PROVIDER_FAILED", "usage_outcome": "FAILED", "usage": NULL_USAGE},
    )
    assert done["state"] == "UNKNOWN" and done["error_code"] == "KB_RECOGNITION_PROVIDER_FAILED"
    [usage] = _usage(c, job)
    assert usage["outcome"] == "FAILED" and usage["cost_yuan"] is None and usage["input_tokens"] is None
    assert (usage["input_price"], usage["output_price"]) == (Decimal("0.8"), Decimal("2.7"))


def test_expired_started_job_is_swept_to_unknown_and_never_reclaimed(c):
    job = _job(c, fallback=None, age_minutes=5)
    token = _claim_job(c, job)["lease_token"]
    _started(c, job, token)
    _expire(c, job)
    newer = _job(c, age_minutes=1)
    assert _claim(c)["job_id"] == str(newer)
    row = _row(c, job)
    assert row["state"] == "UNKNOWN" and row["error_code"] == "KB_RECOGNITION_ATTEMPT_UNKNOWN"
    [usage] = _usage(c, job)
    assert usage["attempt_no"] == 1 and usage["outcome"] == "UNKNOWN" and usage["model"] == PRIMARY
    for _ in range(3):
        claimed = _claim(c)
        assert claimed is None or claimed["job_id"] != str(job)
    assert len(_usage(c, job)) == 1
    _assert_usage_invariant(c, job)


def test_expired_primary_attempt_is_requeued_for_fallback(c):
    job = _job(c, age_minutes=5)
    _job(c, age_minutes=1)  # 新任务在后：回到排队的后备任务保留原 created_at，先被领走
    token = _claim_job(c, job)["lease_token"]
    _started(c, job, token)
    _expire(c, job)
    claimed = _claim_job(c, job)
    assert claimed["attempt_no"] == 2 and claimed["model"] == FALLBACK and claimed["state"] == "RUNNING"
    assert (
        claimed["fallback_reason"] == "KB_RECOGNITION_ATTEMPT_UNKNOWN" and claimed["primary_called"] is True
    )
    assert claimed["attempt_started_at"] is None and claimed["input_price"] is None
    [usage] = _usage(c, job)
    assert (usage["attempt_no"], usage["model"], usage["outcome"]) == (1, PRIMARY, "UNKNOWN")
    assert (usage["input_price"], usage["output_price"]) == (Decimal("0.8"), Decimal("2.7"))
    _started(c, job, claimed["lease_token"], input_price=0.4, output_price=2.4)
    _expire(c, job)
    for _ in range(3):
        again = _claim(c)
        assert again is None or again["job_id"] != str(job)
    row = _row(c, job)
    assert row["state"] == "UNKNOWN" and row["error_code"] == "KB_RECOGNITION_ATTEMPT_UNKNOWN"
    usage = _usage(c, job)
    assert len(usage) == 2 and (usage[1]["attempt_no"], usage[1]["model"]) == (2, FALLBACK)
    assert (usage[1]["input_price"], usage[1]["output_price"]) == (Decimal("0.4"), Decimal("2.4"))
    _assert_usage_invariant(c, job)


def test_expired_primary_without_priced_fallback_is_final(c):
    job = _job(c)
    token = _claim_job(c, job, [PRIMARY])["lease_token"]
    _started(c, job, token)
    _expire(c, job)
    claimed = _claim(c, [PRIMARY])
    assert claimed is None or claimed["job_id"] != str(job)
    row = _row(c, job)
    assert row["state"] == "UNKNOWN" and row["attempt_no"] == 1 and len(_usage(c, job)) == 1


def test_fallback_operation_rules(c):
    timeout = {
        "error_code": "KB_RECOGNITION_PROVIDER_TIMEOUT",
        "usage_outcome": "UNKNOWN",
        "usage": NULL_USAGE,
    }
    # 已发出后换后备：写第 1 次用量、回排队
    job = _job(c, age_minutes=5)
    token = _claim_job(c, job)["lease_token"]
    _started(c, job, token)
    queued = _op(c, job, token, "FALLBACK", timeout)
    assert queued["state"] == "QUEUED" and queued["attempt_no"] == 2 and queued["model"] == FALLBACK
    assert queued["lease_token"] is None and queued["error_code"] is None
    assert queued["fallback_reason"] == "KB_RECOGNITION_PROVIDER_TIMEOUT"
    assert [(u["attempt_no"], u["model"], u["outcome"]) for u in _usage(c, job)] == [(1, PRIMARY, "UNKNOWN")]
    token = _claim_job(c, job)["lease_token"]
    _started(c, job, token, 0.4, 2.4)
    _fails(c, CONFLICT, lambda: _op(c, job, token, "FALLBACK", timeout))  # 第 2 次不能再换
    _assert_usage_invariant(c, job)
    # 没有后备不能换
    lone = _job(c, fallback=None, age_minutes=4)
    token = _claim_job(c, lone)["lease_token"]
    _started(c, lone, token)
    _fails(c, CONFLICT, lambda: _op(c, lone, token, "FALLBACK", timeout))
    _op(c, lone, token, "UNKNOWN", {**timeout, "usage_outcome": "UNKNOWN"})
    # 不合格结果换后备后，第 2 次发出前失败 → 终态取第 1 次结论（不合格）
    bad = _job(c, age_minutes=3)
    token = _claim_job(c, bad)["lease_token"]
    _started(c, bad, token)
    _op(
        c,
        bad,
        token,
        "FALLBACK",
        {"error_code": "KB_RECOGNITION_RESULT_INVALID", "usage_outcome": "SUCCEEDED", "usage": USAGE},
    )
    token = _claim_job(c, bad)["lease_token"]
    done = _op(c, bad, token, "FAILED_BEFORE_ATTEMPT", {"error_code": "KB_RECOGNITION_PERMISSION_CHANGED"})
    assert done["state"] == "INVALID_RESULT" and done["error_code"] == "KB_RECOGNITION_PERMISSION_CHANGED"
    assert len(_usage(c, bad)) == 1 and _usage(c, bad)[0]["outcome"] == "SUCCEEDED"
    _assert_usage_invariant(c, bad)
    # 主模型配置问题：发出前直接换，不写用量
    config = _job(c, age_minutes=2)
    token = _claim_job(c, config)["lease_token"]
    _fails(
        c,
        CONFLICT,
        lambda: _op(
            c, config, token, "FALLBACK_BEFORE_ATTEMPT", {"error_code": "KB_RECOGNITION_PERMISSION_CHANGED"}
        ),
    )
    queued = _op(c, config, token, "FALLBACK_BEFORE_ATTEMPT", {"error_code": "KB_RECOGNITION_PRICE_MISSING"})
    assert queued["state"] == "QUEUED" and queued["attempt_no"] == 2 and queued["primary_called"] is False
    assert _usage(c, config) == []
    token = _claim_job(c, config)["lease_token"]
    done = _op(
        c, config, token, "FAILED_BEFORE_ATTEMPT", {"error_code": "KB_RECOGNITION_KNOWLEDGE_UNAVAILABLE"}
    )
    assert done["state"] == "FAILED_BEFORE_ATTEMPT" and _usage(c, config) == []
    _assert_usage_invariant(c, config)


def test_expired_unstarted_job_is_reclaimed(c):
    job = _job(c)
    old = _claim_job(c, job)["lease_token"]
    _expire(c, job)
    claimed = _claim_job(c, job)
    assert claimed["attempts"] == 2 and claimed["lease_token"] != old and claimed["attempt_no"] == 1
    _fails(c, CONFLICT, lambda: _op(c, job, old, "READ"))
    assert _op(c, job, claimed["lease_token"], "READ")["job_id"] == str(job)
    assert _usage(c, job) == []


def test_export_rows_only_reviewed_and_no_personal_fields(c):
    user, _ = add_member(c, "FARMER")
    c.execute("UPDATE farm.business_users SET display_name='导出测试张三' WHERE user_id=%s", (user,))
    reviewed = _job(c, user=user)
    _job(c, user=user)
    c.execute("UPDATE farm.kb_recognition_jobs SET note='备注不导出' WHERE created_by=%s", (user,))
    c.execute(
        "UPDATE farm.kb_recognition_jobs SET state='SUCCEEDED',result=%s,finished_at=now() WHERE job_id=%s",
        (Jsonb(RESULT), reviewed),
    )
    c.execute(
        "INSERT INTO farm.kb_recognition_reviews(organization_id,job_id,reviewer_id,reviewer_origin,"
        "client_command_id,request_hash,verdict,answer) "
        "SELECT organization_id,job_id,created_by,'COMPANY',gen_random_uuid(),'v1','WRONG',%s "
        "FROM farm.kb_recognition_jobs WHERE job_id=%s",
        (Jsonb({"type": "NOT_IN_LIBRARY", "name": "烂鳃"}), reviewed),
    )
    org = _row(c, reviewed)["organization_id"]
    _runtime(c)
    rows = c.execute(
        "SELECT farm.kb_recognition_export_rows(%s, now()-interval '30 days', now()+interval '1 day') AS r",
        (org,),
    ).fetchone()["r"]
    assert [r["job_id"] for r in rows] == [str(reviewed)]
    item = rows[0]
    assert set(item) == {
        "job_id",
        "species_key",
        "model",
        "knowledge_version",
        "image_kind",
        "result",
        "created_at",
        "images",
        "reviews",
    }
    assert set(item["images"][0]) == {"position", "asset_id", "sha256", "content_type"}
    assert item["reviews"][0]["verdict"] == "WRONG" and item["reviews"][0]["reviewer_origin"] == "COMPANY"
    text = c.execute(
        "SELECT farm.kb_recognition_export_rows(%s, now()-interval '30 days', now()+interval '1 day')"
        "::text AS t",
        (org,),
    ).fetchone()["t"]
    for forbidden in ("导出测试张三", "备注不导出", "user_id", "phone", str(user)):
        assert forbidden not in text


def test_runtime_cannot_read_usage_table_directly(c):
    _runtime(c)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT 1 FROM farm.model_usage_records")
