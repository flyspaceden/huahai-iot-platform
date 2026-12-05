"""AI 拍照识别 Task 1：迁移 090（识别任务、照片、判断、用量四张表 + 上传用途 + 读写函数）。

前提：本地专用测试库（.local/farm-dev/owner-dsn）。模块开始时 owner 自动提交连接依次执行
092_down（文件不存在则跳过）、090_down、090、090（验证可重复执行）；每个数据用例在一个事务里建数据、结束回滚。
只测主要约定。"""

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_member_adjustments_postgres import DSN_FILE, ORG, OTHER_ORG, add_member, as_member
from test_member_adjustments_postgres import database as tx_database

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "sql/baseline/next/090_kb_recognition.sql"
DOWN = ROOT / "sql/baseline/next/rollback/090_kb_recognition_down.sql"
DOWN_092 = ROOT / "sql/baseline/next/rollback/092_kb_recognition_queue_down.sql"
TABLES = ("kb_recognition_jobs", "kb_recognition_images", "kb_recognition_reviews", "model_usage_records")
UNIT_A = "40000000-0000-4000-8000-000000000001"
UNIT_B = "40000000-0000-4000-8000-000000000002"
PRIMARY, FALLBACK = "qwen3.8-flash", "qwen4-35b-a3b"


def _owner_autocommit():
    dsn = DSN_FILE.read_text().strip()
    connection = psycopg.connect(dsn, autocommit=True)
    assert connection.info.dbname == "huahai_farm_local_20261015" and connection.info.host == "127.0.0.1"
    return connection


@pytest.fixture(scope="module", autouse=True)
def migrated():
    if not DSN_FILE.exists():
        pytest.skip("未起本机专用测试库")
    with _owner_autocommit() as c:
        if DOWN_092.exists():
            c.execute(DOWN_092.read_text())
        c.execute(DOWN.read_text())
        c.execute(UP.read_text())
        c.execute(UP.read_text())


def _asset(c, user, org=ORG, purpose="KB_RECOGNITION", state="VERIFIED", content_type="image/jpeg"):
    c.execute("RESET ROLE")
    return c.execute(
        "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,object_key,sha256,"
        "content_type,byte_size,upload_state,upload_purpose) "
        "VALUES(%s,%s,gen_random_uuid(),'kb/test',%s,%s,1000,%s,%s) "
        "RETURNING asset_id",
        (org, user, uuid4().hex + uuid4().hex, content_type, state, purpose),
    ).fetchone()["asset_id"]


def _images(assets):
    return Jsonb([{"asset_id": str(a), "width": 3000, "height": 4000} for a in assets])


def _create(
    c, user, assets, *, client=None, request_hash="h1", unit=None, model=PRIMARY, fallback=FALLBACK, org=ORG
):
    as_member(c, user, org)
    return c.execute(
        "SELECT farm.kb_recognition_create(%s,'fish',%s,'',%s,%s,%s,%s) AS r",
        (client or uuid4(), unit, model, fallback, _images(assets), request_hash),
    ).fetchone()["r"]


def _new_job(c, unit=None, role="FARMER", scope="ALL_COMPANY"):
    user, _ = add_member(c, role, scope)
    job = _create(c, user, [_asset(c, user)], unit=unit)["job_id"]
    return user, job


def _retry(c, view, source, *, client=None, request_hash="r1", model=PRIMARY, fallback=FALLBACK):
    return c.execute(
        "SELECT farm.kb_recognition_retry(%s,%s,%s,%s,%s,%s) AS r",
        (view, source, client or uuid4(), model, fallback, request_hash),
    ).fetchone()["r"]


def _get(c, view, job):
    return c.execute("SELECT farm.kb_recognition_get(%s,%s) AS r", (view, job)).fetchone()["r"]


def _job_row(c, job):
    c.execute("RESET ROLE")
    return c.execute("SELECT * FROM farm.kb_recognition_jobs WHERE job_id=%s", (job,)).fetchone()


def _platform(c, user):
    as_member(c, user)
    c.execute(
        "SELECT set_config('farm.platform_super_admin','true',true),set_config('farm.admin_id',%s,true)",
        (str(uuid4()),),
    )


def _fails(c, code, call):
    with pytest.raises(psycopg.Error) as error, c.transaction():
        call()
    assert f"HUAI_REASON:{code}" in str(error.value)


def _succeed(c, job):
    c.execute("RESET ROLE")
    c.execute(
        "UPDATE farm.kb_recognition_jobs SET state='SUCCEEDED',result=%s,finished_at=now() WHERE job_id=%s",
        (Jsonb({"outcome": "NO_MATCH", "candidates": [], "no_match_reason": "库里没有"}), job),
    )


def _review(c, view, job, command, verdict="CORRECT", request_hash="v1"):
    return c.execute(
        "SELECT farm.kb_recognition_add_review(%s,%s,%s,%s,%s,%s) AS r",
        (view, job, command, verdict, Jsonb({"type": "NOT_IN_LIBRARY", "name": None}), request_hash),
    ).fetchone()["r"]


def test_tables_forced_rls_and_no_runtime_table_privileges():
    with tx_database() as c:
        for table in TABLES:
            row = c.execute(
                "SELECT relrowsecurity,relforcerowsecurity,"
                "has_table_privilege('huahai_farm_runtime',oid,'SELECT') AS s,"
                "has_table_privilege('huahai_farm_runtime',oid,'INSERT') AS i,"
                "has_table_privilege('huahai_farm_runtime',oid,'UPDATE') AS u,"
                "has_table_privilege('huahai_farm_runtime',oid,'DELETE') AS d "
                "FROM pg_class WHERE oid=to_regclass(%s)",
                ("farm." + table,),
            ).fetchone()
            assert row is not None, table
            assert row["relrowsecurity"] and row["relforcerowsecurity"], table
            assert not (row["s"] or row["i"] or row["u"] or row["d"]), table


def test_upload_purpose_check_accepts_kb_and_keeps_old_values():
    with tx_database() as c:
        user, _ = add_member(c, "FARMER")
        for purpose in (
            "KB_RECOGNITION",
            "POND_MAP",
            "ALERT_RULE_IMPORT",
            "LAB_REPORT",
            "QUALITY_REPORT",
            "REPORT_STANDARD_SOURCE",
        ):
            _asset(c, user, purpose=purpose)
        with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
            _asset(c, user, purpose="OTHER")


def test_create_is_idempotent_and_conflicts_on_changed_payload():
    with tx_database() as c:
        user, _ = add_member(c, "FARMER")
        asset = _asset(c, user)
        client = uuid4()
        first = _create(c, user, [asset], client=client)
        assert first["replayed"] is False
        again = _create(c, user, [asset], client=client)
        assert again == {"job_id": first["job_id"], "replayed": True}
        c.execute("RESET ROLE")
        count = c.execute(
            "SELECT count(*) AS n FROM farm.kb_recognition_jobs WHERE client_job_id=%s", (client,)
        ).fetchone()["n"]
        assert count == 1
        _fails(
            c, "COMMAND_PAYLOAD_CONFLICT", lambda: _create(c, user, [asset], client=client, request_hash="h2")
        )


def test_create_freezes_primary_and_fallback_models():
    with tx_database() as c:
        user, _ = add_member(c, "FARMER")
        job = _create(c, user, [_asset(c, user)])["job_id"]
        row = _job_row(c, job)
        assert (row["primary_model"], row["model"], row["fallback_model"], row["attempt_no"]) == (
            PRIMARY,
            PRIMARY,
            FALLBACK,
            1,
        )
        assert row["origin"] == "MINIAPP" and row["state"] == "QUEUED"
        for fallback in ("", PRIMARY):
            other = _create(c, user, [_asset(c, user)], fallback=fallback)["job_id"]
            assert _job_row(c, other)["fallback_model"] is None
        no_fallback = other
        # 库层：第 2 次必须是冻结的后备模型、且带换模型原因；没有第 3 次
        c.execute("RESET ROLE")
        for sets in (
            "attempt_no=2,model='qwen4-35b-a3b',fallback_reason='X'",  # 本条后备为 NULL
            "attempt_no=3",
        ):
            with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
                c.execute(f"UPDATE farm.kb_recognition_jobs SET {sets} WHERE job_id=%s", (no_fallback,))
        with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
            c.execute(
                "UPDATE farm.kb_recognition_jobs SET attempt_no=2,fallback_reason='X' WHERE job_id=%s", (job,)
            )  # model 仍是主模型
        # 重新识别：模型不复制，按当前配置重新冻结、从主模型开始
        as_member(c, user)
        retried = _retry(c, "MINE", no_fallback, fallback=FALLBACK)["job_id"]
        row = _job_row(c, retried)
        assert (row["attempt_no"], row["model"], row["fallback_model"], str(row["retry_of"])) == (
            1,
            PRIMARY,
            FALLBACK,
            no_fallback,
        )
        # 用量：(feature_code, source_id, attempt_no) 唯一
        insert = (
            "INSERT INTO farm.model_usage_records(organization_id,actor_id,feature_code,source_id,attempt_no,"
            "provider,model,outcome,input_price,output_price) "
            "VALUES(%s,%s,'KB_RECOGNITION',%s,%s,'bailian',%s,'UNKNOWN',0.8,2.7)"
        )
        c.execute(insert, (ORG, user, job, 1, PRIMARY))
        c.execute(insert, (ORG, user, job, 2, FALLBACK))
        with pytest.raises(psycopg.errors.UniqueViolation), c.transaction():
            c.execute(insert, (ORG, user, job, 1, PRIMARY))


def test_create_rejects_bad_assets():
    with tx_database() as c:
        user, _ = add_member(c, "FARMER")
        other, _ = add_member(c, "FARMER")
        good = _asset(c, user)
        cases = (
            [_asset(c, other)],
            [_asset(c, user, purpose="POND_MAP")],
            [_asset(c, user, state="UPLOADED")],
            [good, good],
            [],
            [_asset(c, user) for _ in range(4)],
        )
        for assets in cases:
            _fails(c, "KB_RECOGNITION_ASSET_INVALID", lambda assets=assets: _create(c, user, assets))


def test_create_unit_invisible_is_unit_not_found():
    with tx_database() as c:
        outsider, _ = add_member(c, "FARMER", org=OTHER_ORG)
        scoped, _ = add_member(c, "FARMER", "SCOPED")
        for user, org in ((outsider, OTHER_ORG), (scoped, ORG)):
            asset = _asset(c, user, org=org)
            _fails(
                c,
                "KB_RECOGNITION_UNIT_NOT_FOUND",
                lambda user=user, org=org, asset=asset: _create(c, user, [asset], unit=UNIT_A, org=org),
            )


def test_platform_guc_cannot_create_or_retry():
    with tx_database() as c:
        user, job = _new_job(c)
        admin_user, _ = add_member(c, "FARMER")
        asset = _asset(c, admin_user)

        def create():
            _platform(c, admin_user)
            c.execute(
                "SELECT farm.kb_recognition_create(%s,'fish',NULL,'',%s,%s,%s,'h')",
                (uuid4(), PRIMARY, FALLBACK, _images([asset])),
            )

        def retry():
            _platform(c, admin_user)
            _retry(c, "PLATFORM", job)

        _fails(c, "KB_RECOGNITION_PLATFORM_READONLY", create)
        _fails(c, "KB_RECOGNITION_PLATFORM_READONLY", retry)


def test_visibility_matrix():
    with tx_database() as c:
        _, job_a = _new_job(c, unit=UNIT_A)
        _, job_b = _new_job(c)
        member_c, membership_c = add_member(c, "FARMER", "SCOPED")
        c.execute(
            "INSERT INTO farm.member_scopes(organization_id,membership_id,unit_id,valid_from,granted_by) "
            "VALUES(%s,%s,%s,now()-interval '1 hour',%s)",
            (ORG, membership_c, UNIT_A, member_c),
        )
        as_member(c, member_c)
        assert _get(c, "MINE", job_a) is not None
        assert _get(c, "MINE", job_b) is None
        assert _get(c, "COMPANY", job_a) is not None and _get(c, "COMPANY", job_b) is not None
        observer, _ = add_member(c, "OBSERVER", "SCOPED")
        as_member(c, observer)
        assert c.execute("SELECT farm.kb_recognition_member() AS m").fetchone()["m"] is True
        assert _get(c, "MINE", job_a) is None
        outsider, _ = add_member(c, "MANAGER", org=OTHER_ORG)
        as_member(c, outsider, OTHER_ORG)
        assert _get(c, "COMPANY", job_a) is None
        stranger = uuid4()
        c.execute("RESET ROLE")
        c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'非成员')", (stranger,))
        as_member(c, stranger)
        assert _get(c, "COMPANY", job_a) is None
        assert _get(c, "PLATFORM", job_a) is None  # GUC 不是 true
        _platform(c, stranger)
        got = _get(c, "PLATFORM", job_a)
        assert got is not None and _get(c, "PLATFORM", job_b) is not None
        assert got["unit_name"] == "演练A塘" and got["images"][0]["index"] == 1 and got["review"] is None
        assert got["model"] == PRIMARY and got["attempt_no"] == 1


def test_list_filters_and_order():
    with tx_database() as c:
        user, _ = add_member(c, "MANAGER")
        jobs = [_create(c, user, [_asset(c, user)])["job_id"] for _ in range(3)]
        c.execute("RESET ROLE")
        for job, at in zip(
            jobs, ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z", "2026-12-04T16:30:00Z"), strict=True
        ):
            c.execute("UPDATE farm.kb_recognition_jobs SET created_at=%s WHERE job_id=%s", (at, job))
        _succeed(c, jobs[0])
        as_member(c, user)
        _review(c, "COMPANY", jobs[0], uuid4())

        def listed(filters=None, after=None, limit=10, view="COMPANY", mine=False):
            rows = c.execute(
                "SELECT farm.kb_recognition_list(%s,%s,%s,%s,%s) AS r",
                (view, mine, Jsonb(filters or {}), Jsonb(after) if after else None, limit),
            ).fetchone()["r"]
            return rows

        rows = listed()
        assert [r["job_id"] for r in rows] == [str(j) for j in reversed(jobs)]
        first = listed(limit=2)
        rest = listed(after={"created_at": first[-1]["created_at"], "job_id": first[-1]["job_id"]}, limit=2)
        assert [r["job_id"] for r in first + rest] == [str(j) for j in reversed(jobs)]
        assert [r["job_id"] for r in listed({"reviewed": "no"})] == [str(jobs[2]), str(jobs[1])]
        assert [r["job_id"] for r in listed({"reviewed": "yes"})] == [str(jobs[0])]
        assert [r["job_id"] for r in listed({"from": "2026-12-05", "to": "2026-12-05"})] == [str(jobs[2])]
        assert [r["job_id"] for r in listed({"state": "SUCCEEDED", "species_key": "fish"})] == [str(jobs[0])]


def test_review_rules():
    with tx_database() as c:
        _, job = _new_job(c)
        boss, _ = add_member(c, "MANAGER")
        as_member(c, boss)
        _fails(c, "KB_RECOGNITION_NOT_REVIEWABLE", lambda: _review(c, "COMPANY", job, uuid4()))
        _succeed(c, job)
        as_member(c, boss)
        _review(c, "COMPANY", job, uuid4(), "WRONG")
        _platform(c, boss)
        _review(c, "PLATFORM", job, uuid4(), "CORRECT")
        as_member(c, boss)
        command = uuid4()
        first = _review(c, "COMPANY", job, command, "WRONG")
        assert first["replayed"] is False
        review = _get(c, "COMPANY", job)["review"]
        assert review["reviewer_origin"] == "PLATFORM" and review["verdict"] == "CORRECT"
        again = _review(c, "COMPANY", job, command, "WRONG")
        assert again == {"review_id": first["review_id"], "replayed": True}
        c.execute("RESET ROLE")
        count = c.execute(
            "SELECT count(*) AS n FROM farm.kb_recognition_reviews WHERE job_id=%s", (job,)
        ).fetchone()["n"]
        assert count == 3
        # 判断只追加
        with pytest.raises(psycopg.Error), c.transaction():
            c.execute("UPDATE farm.kb_recognition_reviews SET verdict='WRONG' WHERE job_id=%s", (job,))
        as_member(c, boss)
        _fails(c, "SCOPE_FORBIDDEN", lambda: _review(c, "MINE", job, uuid4()))


def test_asset_visible_follows_job_visibility():
    with tx_database() as c:
        user_a, _ = add_member(c, "FARMER")
        asset = _asset(c, user_a)
        _create(c, user_a, [asset])
        lonely = _asset(c, user_a)
        member_c, _ = add_member(c, "MANAGER")
        member_d, _ = add_member(c, "FARMER", "SCOPED")
        visible = "SELECT farm.kb_recognition_asset_visible(%s,%s) AS v"
        as_member(c, member_c)
        assert c.execute(visible, ("COMPANY", asset)).fetchone()["v"] is True
        assert c.execute(visible, ("COMPANY", lonely)).fetchone()["v"] is False
        as_member(c, member_d)
        assert c.execute(visible, ("MINE", asset)).fetchone()["v"] is False


def test_rollback_refuses_when_data_exists_then_rerun_is_clean():
    user, job = uuid4(), None
    with _owner_autocommit() as c:
        try:
            c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,'回退用例')", (user,))
            job = c.execute(
                "INSERT INTO farm.kb_recognition_jobs(organization_id,created_by,origin,client_job_id,"
                "request_hash,species_key,primary_model,model) "
                "VALUES(%s,%s,'MINIAPP',gen_random_uuid(),'h','fish',%s,%s) "
                "RETURNING job_id",
                (ORG, user, PRIMARY, PRIMARY),
            ).fetchone()[0]
            with pytest.raises(psycopg.Error) as refused:
                c.execute(DOWN.read_text())
            assert "拒绝回退 090" in str(refused.value)
            c.execute("ROLLBACK")  # 脚本自带 BEGIN，报错后结束那个事务
        finally:
            if job is not None:
                c.execute("DELETE FROM farm.kb_recognition_jobs WHERE job_id=%s", (job,))
            c.execute("DELETE FROM farm.business_users WHERE user_id=%s", (user,))
        c.execute(DOWN.read_text())
        assert c.execute("SELECT to_regclass('farm.kb_recognition_jobs')").fetchone()[0] is None
        c.execute(UP.read_text())
        c.execute(UP.read_text())
        assert c.execute("SELECT to_regclass('farm.kb_recognition_jobs')").fetchone()[0] is not None
