"""承保基地 AI 分析报告第 1 期（SQL 095）：生成任务用的函数（ai_report_grants / enqueue / claim /
renew / context / channel_rows / weather_rows / save_llm / finish / empty / fail）、
runtime_task_scopes 认识 'ai-reports'，以及回退。
前提：本地专用测试库（已执行到 next/077，并已提交 090–093）。每个用例在一个事务内执行 094、095（去掉 BEGIN/COMMIT）、
造数，结束整体回滚。"""

import hashlib
import json
from contextlib import contextmanager
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_insurers_070_postgres import DSN_FILE, ROOT, _company, _strip

NEXT = ROOT / "sql/baseline/next"
UP_094 = NEXT / "094_ai_report_core.sql"
UP = NEXT / "095_ai_report_worker.sql"
DOWN = NEXT / "rollback/095_ai_report_worker_down.sql"
TODAY = date.today()
START, END = TODAY - timedelta(days=70), TODAY - timedelta(days=41)  # 已结束的一期
DAY_MS = 86_400_000


@contextmanager
def _tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            c.execute(_strip(UP_094.read_text()))
            c.execute(_strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


def _owner(c):
    c.execute("RESET ROLE")
    c.execute("SELECT set_config('farm.organization_id','',true)")


def _task(c, org):
    """切到运行账号，以 org 这家公司的任务身份调用。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true)", (str(org),))


def _call(c, org, fn, *args):
    _task(c, org)
    try:
        return c.execute(f"SELECT {fn}({','.join(['%s'] * len(args))})", args).fetchone()[0]
    finally:
        _owner(c)


def _rows(c, org, fn, *args):
    _task(c, org)
    try:
        return c.execute(f"SELECT * FROM {fn}({','.join(['%s'] * len(args))})", args).fetchall()
    finally:
        _owner(c)


def _raises(c, reason, org, fn, *args):
    with pytest.raises(psycopg.Error, match=reason), c.transaction():
        _task(c, org)
        c.execute(f"SELECT * FROM {fn}({','.join(['%s'] * len(args))})", args)
    _owner(c)


def _one(c, sql, params=()):
    return c.execute(sql, params).fetchone()[0]


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _asset(c, org, user, purpose):
    return str(
        _one(
            c,
            "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,content_type,"
            "byte_size,upload_state,upload_purpose) VALUES(%s,%s,gen_random_uuid(),'application/pdf',"
            "100,'VERIFIED',%s) RETURNING asset_id",
            (org, user, purpose),
        )
    )


@pytest.fixture
def scene():
    """一家养殖公司（两口塘，授权只含 1 号塘）和第二个基地、一家保险公司及其可出报告的授权；另一家公司。"""
    with _tx() as c:
        farm = _company(c, "报告任务养殖")
        other = _company(c, "报告任务别家", units=1)
        station2 = str(
            _one(
                c,
                "INSERT INTO iot.stations(organization_id,station_code,name,station_type) "
                "VALUES(%s,%s,'二号基地','AQUACULTURE') RETURNING station_id",
                (farm.org, "AIR-" + uuid4().hex[:12]),
            )
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station2,))
        insurer = str(
            _one(
                c,
                "INSERT INTO farm.insurers(name) VALUES(%s) RETURNING insurer_id",
                ("任务保险" + uuid4().hex[:6],),
            )
        )
        valid_from = TODAY - timedelta(days=70)
        grant = str(
            _one(
                c,
                "INSERT INTO farm.insurer_grants(insurer_id,organization_id,scope_mode,categories,"
                "valid_from,valid_until) VALUES(%s,%s,'UNITS',ARRAY['PROFILE','READINGS','DOCUMENTS',"
                "'WEATHER'],(%s::date)::timestamp AT TIME ZONE 'Asia/Shanghai',"
                "(%s::date)::timestamp AT TIME ZONE 'Asia/Shanghai') RETURNING grant_id",
                (insurer, farm.org, valid_from, valid_from + timedelta(days=365)),
            )
        )
        c.execute(
            "INSERT INTO farm.insurer_grant_units(grant_id,unit_id) VALUES(%s,%s)", (grant, farm.units[0])
        )
        user = _one(
            c,
            "INSERT INTO farm.business_users(display_name,phone) VALUES('任务',%s) RETURNING user_id",
            ("+86139" + str(uuid4().int)[:8],),
        )
        yield SimpleNamespace(
            c=c,
            farm=farm,
            org=farm.org,
            station=farm.station,
            pond=farm.units[0],
            pond2=farm.units[1],
            station2=station2,
            other=other,
            insurer=insurer,
            grant=grant,
            user=user,
        )


def _enqueue(s, index=1, start=START, end=END, org=None, grant=None, station=None):
    return _call(
        s.c,
        org or s.org,
        "farm.ai_report_enqueue",
        grant or s.grant,
        station or s.station,
        "MONTH",
        index,
        start,
        end,
    )


def _claimed(s):
    _enqueue(s)
    return _call(s.c, s.org, "farm.ai_report_claim")


def _state(c, report):
    return c.execute(
        "SELECT r.state, j.status FROM farm.ai_reports r JOIN farm.ai_report_jobs j USING(report_id) "
        "WHERE r.report_id=%s ORDER BY j.created_at DESC LIMIT 1",
        (report,),
    ).fetchone()


def _version(s, sha_seed="v1", **extra):
    return json.dumps(
        {
            "content_sha256": _sha(sha_seed),
            "payload": {"schema": "ai-report-facts-v1"},
            "unit_ids": [s.pond],
            "insurer_asset_id": _asset(s.c, s.org, s.user, "AI_REPORT_INSURER"),
            "company_asset_id": _asset(s.c, s.org, s.user, "AI_REPORT_COMPANY"),
            "insurer_pdf_sha256": _sha(sha_seed + "i"),
            "company_pdf_sha256": _sha(sha_seed + "c"),
            **extra,
        }
    )


def test_enqueue_is_idempotent_and_only_for_reportable_grants(scene):
    s, c = scene, scene.c
    grants = _call(c, s.org, "farm.ai_report_grants")
    assert grants == [
        {
            "grant_id": s.grant,
            "insurer_id": s.insurer,
            "insured_from": START.isoformat(),
            "insured_until": (START + timedelta(days=364)).isoformat(),
            "station_ids": [s.station],
        }
    ]
    report = _enqueue(s)
    assert report is not None and _enqueue(s) is None
    row = c.execute(
        "SELECT insurer_id::text, organization_id::text, insured_from, insurer_no, company_no, state "
        "FROM farm.ai_reports WHERE report_id=%s",
        (report,),
    ).fetchone()
    tail = START.strftime("%Y%m%d")
    assert row[:3] == (s.insurer, s.org, START) and row[5] == "PENDING"
    assert row[3] == f"AIR-M01-{tail}-" + _sha(f"{report}:I")[:6].upper()
    assert row[4] == f"AIC-M01-{tail}-" + _sha(f"{report}:C")[:6].upper()
    assert _one(c, "SELECT reason FROM farm.ai_report_jobs WHERE report_id=%s", (report,)) == "SCHEDULED"
    assert (
        _enqueue(s, index=2, start=TODAY - timedelta(days=5), end=TODAY + timedelta(days=1)) is None
    )  # 还没结束的一期
    assert _enqueue(s, index=3, org=s.other.org) is None  # 别家公司的任务身份

    # 任一条件不满足：不出现在 grants 里，也不入队
    for sql, params in (
        (
            "UPDATE farm.insurer_grants SET categories=array_remove(categories,'DOCUMENTS') "
            "WHERE grant_id=%s",
            (s.grant,),
        ),
        (
            "UPDATE farm.insurer_grants SET insured_from=NULL, insured_until=NULL WHERE grant_id=%s",
            (s.grant,),
        ),
        ("UPDATE iot.stations SET data_truth='TEST_ONLY' WHERE station_id=%s", (s.station,)),
        ("UPDATE iot.organizations SET source_type='TEST_GENERATOR' WHERE organization_id=%s", (s.org,)),
        ("UPDATE farm.insurer_grants SET status='REVOKED', revoked_at=now() WHERE grant_id=%s", (s.grant,)),
        ("UPDATE farm.insurers SET status='SUSPENDED' WHERE insurer_id=%s", (s.insurer,)),
    ):
        with c.transaction(force_rollback=True):
            c.execute(sql, params)
            assert _call(c, s.org, "farm.ai_report_grants") == [], sql
            assert _enqueue(s, index=4) is None, sql
    # 授权里没有塘的基地不可出
    assert _enqueue(s, index=5, station=s.station2) is None


def test_claim_renew_and_lease_expiry(scene):
    s, c = scene, scene.c
    job = _claimed(s)
    assert job["next_version"] == 1 and job["attempts"] == 1 and job["reason"] == "SCHEDULED"
    assert job["data_cutoff_at"] is not None and job["period_start"] == START.isoformat()
    assert _call(c, s.org, "farm.ai_report_claim") is None
    assert _call(c, s.org, "farm.ai_report_renew", job["job_id"], job["lease_token"]) is True
    assert _call(c, s.org, "farm.ai_report_renew", job["job_id"], str(uuid4())) is False
    cutoff = _one(c, "SELECT data_cutoff_at FROM farm.ai_report_jobs WHERE job_id=%s", (job["job_id"],))
    # 租约过期：别的进程可以重新领，截止时间不变；旧令牌作废
    c.execute(
        "UPDATE farm.ai_report_jobs SET lease_until=now()-interval '1 second' WHERE job_id=%s",
        (job["job_id"],),
    )
    again = _call(c, s.org, "farm.ai_report_claim")
    assert again["job_id"] == job["job_id"] and again["lease_token"] != job["lease_token"]
    assert again["attempts"] == 2
    assert (
        _one(c, "SELECT data_cutoff_at FROM farm.ai_report_jobs WHERE job_id=%s", (job["job_id"],)) == cutoff
    )
    _raises(c, "REPORT_LEASE_CONFLICT", s.org, "farm.ai_report_context", job["job_id"], job["lease_token"])


def test_reading_functions_check_lease_and_scope(scene):
    s, c = scene, scene.c
    job = _claimed(s)
    jid, token = job["job_id"], job["lease_token"]
    ctx = _call(c, s.org, "farm.ai_report_context", jid, token)
    assert [u["unit_id"] for u in ctx["units"]] == [s.pond]
    assert ctx["station"]["station_id"] == s.station and ctx["company_enabled"] is False
    assert (
        ctx["categories"] == ["PROFILE", "READINGS", "DOCUMENTS", "WEATHER"] and ctx["weather_versions"] == []
    )
    _raises(c, "REPORT_LEASE_CONFLICT", s.org, "farm.ai_report_context", jid, str(uuid4()))

    since = int(
        _one(
            c, "SELECT extract(epoch FROM (%s::date)::timestamp AT TIME ZONE 'Asia/Shanghai')*1000", (START,)
        )
    )
    until = since + 30 * DAY_MS
    ch = "farm.ai_report_channel_rows"
    assert _rows(c, s.org, ch, jid, token, s.pond, since, until) == []  # 范围内：没有读数就是空
    _raises(c, "RESOURCE_NOT_FOUND", s.org, ch, jid, str(uuid4()), s.pond, since, until)  # 令牌不对
    _raises(c, "RESOURCE_NOT_FOUND", s.org, ch, jid, token, s.pond2, since, until)  # 塘不在授权里
    _raises(c, "RESOURCE_NOT_FOUND", s.org, ch, jid, token, s.pond, since - 2 * DAY_MS, until)  # 超出本期
    _raises(c, "RESOURCE_NOT_FOUND", s.other.org, ch, jid, token, s.pond, since, until)  # 别家公司

    we = "farm.ai_report_weather_rows"
    _raises(c, "RESOURCE_NOT_FOUND", s.org, we, jid, str(uuid4()), s.station, 1, since, until)
    _raises(c, "RESOURCE_NOT_FOUND", s.org, we, jid, token, s.station2, 1, since, until)  # 不是这份报告的基地
    _raises(
        c, "VALIDATION_FAILED", s.org, we, jid, token, s.station, 1, since, since + 32 * DAY_MS
    )  # 超 31 天
    _raises(c, "RESOURCE_NOT_FOUND", s.org, we, jid, token, s.station, 1, since, until)  # 本基地没有这一版


def test_finish_writes_versions_and_next_version(scene):
    s, c = scene, scene.c
    job = _claimed(s)
    jid, token = job["job_id"], job["lease_token"]
    _call(c, s.org, "farm.ai_report_save_llm", jid, token, _sha("in"), None)
    _call(c, s.org, "farm.ai_report_save_llm", jid, token, _sha("in"), json.dumps({"summary": []}))
    llm = c.execute(
        "SELECT llm_attempted_at IS NOT NULL, llm_result FROM farm.ai_report_jobs WHERE job_id=%s", (jid,)
    ).fetchone()
    assert llm == (True, {"summary": []})
    # 文件用途不对、塘不在授权里：拒绝
    for bad in ({"insurer_asset_id": _asset(c, s.org, s.user, "LAB_REPORT")}, {"unit_ids": [s.pond2]}):
        with pytest.raises(psycopg.Error, match="VALIDATION_FAILED"), c.transaction():
            _task(c, s.org)
            c.execute("SELECT farm.ai_report_finish(%s,%s,%s::jsonb)", (jid, token, _version(s, **bad)))
        _owner(c)
    assert _call(c, s.org, "farm.ai_report_finish", jid, token, _version(s)) == 1
    assert _state(c, job["report_id"]) == ("READY", "SUCCEEDED")
    row = c.execute(
        "SELECT llm_calls, llm_input_tokens, data_cutoff_at IS NOT NULL FROM farm.ai_report_versions "
        "WHERE report_id=%s",
        (job["report_id"],),
    ).fetchone()
    assert row == (0, 0, True)
    _raises(c, "REPORT_LEASE_CONFLICT", s.org, "farm.ai_report_finish", jid, token, _version(s))  # 已结束

    # 平台重新生成：同样内容不新增版本，返回原版本号；内容变了才是第 2 版
    def regenerate():
        c.execute("UPDATE farm.ai_reports SET state='PENDING' WHERE report_id=%s", (job["report_id"],))
        c.execute(
            "INSERT INTO farm.ai_report_jobs(report_id,organization_id,reason) "
            "VALUES(%s,%s,'ADMIN_REGENERATE')",
            (job["report_id"], s.org),
        )
        return _call(c, s.org, "farm.ai_report_claim")

    again = regenerate()
    assert again["next_version"] == 2 and again["reason"] == "ADMIN_REGENERATE"
    assert _call(c, s.org, "farm.ai_report_finish", again["job_id"], again["lease_token"], _version(s)) == 1
    third = regenerate()
    assert (
        _call(
            c,
            s.org,
            "farm.ai_report_finish",
            third["job_id"],
            third["lease_token"],
            _version(s, "v2", llm_calls=1),
        )
        == 2
    )
    assert c.execute(
        "SELECT latest_version, state FROM farm.ai_reports WHERE report_id=%s", (job["report_id"],)
    ).fetchone() == (2, "READY")


def test_empty_and_fail(scene):
    s, c = scene, scene.c
    job = _claimed(s)
    _call(c, s.org, "farm.ai_report_empty", job["job_id"], job["lease_token"])
    assert _state(c, job["report_id"]) == ("EMPTY", "SUCCEEDED")
    assert _call(c, s.org, "farm.ai_report_claim") is None

    second = _enqueue(s, index=2, start=END + timedelta(days=1), end=END + timedelta(days=30))
    job = _call(c, s.org, "farm.ai_report_claim")
    assert job["report_id"] == str(second)
    _call(c, s.org, "farm.ai_report_fail", job["job_id"], job["lease_token"], "模型超时", 60)
    assert _state(c, second) == ("PENDING", "FAILED")
    assert _call(c, s.org, "farm.ai_report_claim") is None  # 还没到重试时间
    c.execute(
        "UPDATE farm.ai_report_jobs SET lease_until=now()-interval '1 second' WHERE job_id=%s",
        (job["job_id"],),
    )
    retry = _call(c, s.org, "farm.ai_report_claim")
    assert retry["job_id"] == job["job_id"] and retry["attempts"] == 2
    _call(c, s.org, "farm.ai_report_fail", retry["job_id"], retry["lease_token"], None, None)  # 不再重试
    assert _state(c, second) == ("FAILED", "FAILED")
    assert _one(c, "SELECT error FROM farm.ai_report_jobs WHERE job_id=%s", (job["job_id"],)) == ""
    assert _call(c, s.org, "farm.ai_report_claim") is None


def test_another_company_cannot_see_or_claim(scene):
    s, c = scene, scene.c
    _enqueue(s)
    assert _call(c, s.other.org, "farm.ai_report_claim") is None
    assert _call(c, s.other.org, "farm.ai_report_grants") == []
    job = _call(c, s.org, "farm.ai_report_claim")
    _raises(
        c, "REPORT_LEASE_CONFLICT", s.other.org, "farm.ai_report_context", job["job_id"], job["lease_token"]
    )
    assert _call(c, s.other.org, "farm.ai_report_renew", job["job_id"], job["lease_token"]) is False
    _raises(
        c, "REPORT_LEASE_CONFLICT", s.other.org, "farm.ai_report_empty", job["job_id"], job["lease_token"]
    )


def _in_scope(c, task, org):
    c.execute("RESET ROLE")
    c.execute(
        "SET LOCAL SESSION AUTHORIZATION huahai_farm_runtime"
    )  # runtime_task_session 要求会话账号是运行账号
    try:
        after = None
        while True:
            rows = c.execute(
                "SELECT organization_id FROM farm.runtime_task_scopes(%s,%s,NULL,32)", (task, after)
            ).fetchall()
            if any(str(r[0]) == str(org) for r in rows):
                return True
            if len(rows) < 32:
                return False
            after = rows[-1][0]
    finally:
        c.execute("RESET SESSION AUTHORIZATION")


def test_runtime_task_scopes_knows_ai_reports_and_grants(scene):
    s, c = scene, scene.c
    c.execute(
        "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
        "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp())",
        (s.station, s.org),
    )
    assert _in_scope(c, "ai-reports", s.org)
    c.execute(
        "UPDATE farm.insurer_grants SET insured_from=NULL, insured_until=NULL WHERE grant_id=%s", (s.grant,)
    )
    assert not _in_scope(c, "ai-reports", s.org)
    # 属主与授权：读数的两个函数属主 huahai_farm_iot_read_owner，其余 huahai_owner；只授运行账号
    for fn, owner in (
        ("farm.ai_report_channel_rows(uuid,uuid,uuid,bigint,bigint)", "huahai_farm_iot_read_owner"),
        ("farm.ai_report_weather_rows(uuid,uuid,uuid,bigint,bigint,bigint)", "huahai_farm_iot_read_owner"),
        ("farm.ai_report_claim()", "huahai_owner"),
        ("farm.ai_report_finish(uuid,uuid,jsonb)", "huahai_owner"),
    ):
        assert (
            _one(c, "SELECT proowner::regrole::text FROM pg_proc WHERE oid=%s::regprocedure", (fn,)) == owner
        )
        assert _one(c, "SELECT has_function_privilege('huahai_farm_runtime',%s,'EXECUTE')", (fn,))
        assert not _one(
            c,
            "SELECT bool_or(a.grantee=0) FROM pg_proc p, aclexplode(p.proacl) a WHERE p.oid=%s::regprocedure",
            (fn,),
        )


def _scopes_body(c):
    return _one(
        c,
        "SELECT prosrc FROM pg_proc WHERE oid='farm.runtime_task_scopes(text,uuid,uuid,integer)'"
        "::regprocedure",
    )


def test_rollback_restores_076_and_reapplies(scene):
    c = scene.c
    c.execute("RESET ROLE")
    c.execute(_strip(DOWN.read_text()))
    c.execute(_strip(DOWN.read_text()))  # 可重复执行
    assert (
        _one(
            c,
            "SELECT count(*) FROM pg_proc WHERE proname LIKE 'ai\\_report\\_%%' "
            "AND pronamespace='farm'::regnamespace",
        )
        == 0
    )
    body = _scopes_body(c)
    assert "ai-reports" not in body and "insurer_alert_deliveries" in body
    original = (NEXT / "076_insurer_alert_push.sql").read_text()
    original = original[original.index("CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(") :]
    original = original[original.index("$$") + 2 : original.index("END $$;")]
    assert body.strip() == (original + "END").strip()
    c.execute(_strip(UP.read_text()))
    assert "'ai-reports'" in _scopes_body(c)


def _expire(c, job_id):
    c.execute(
        "UPDATE farm.ai_report_jobs SET lease_until=now()-interval '1 second' WHERE job_id=%s", (job_id,)
    )


def test_crash_reclaims_stop_after_three_attempts(scene):
    s, c = scene, scene.c
    first = _claimed(s)
    assert _call(c, s.org, "farm.ai_report_finish", first["job_id"], first["lease_token"], _version(s)) == 1
    c.execute("UPDATE farm.ai_reports SET state='PENDING' WHERE report_id=%s", (first["report_id"],))
    job = str(
        _one(
            c,
            "INSERT INTO farm.ai_report_jobs(report_id,organization_id,reason) "
            "VALUES(%s,%s,'ADMIN_REGENERATE') RETURNING job_id",
            (first["report_id"], s.org),
        )
    )
    for attempt in (1, 2, 3):  # 每次领到后进程都中断、租约过期
        got = _call(c, s.org, "farm.ai_report_claim")
        assert (got["job_id"], got["attempts"]) == (job, attempt)
        _expire(c, job)
    assert _call(c, s.org, "farm.ai_report_claim") is None  # 第 4 次不再领
    row = c.execute(
        "SELECT status, error <> '', lease_until FROM farm.ai_report_jobs WHERE job_id=%s", (job,)
    ).fetchone()
    assert row == ("FAILED", True, None)
    assert c.execute(
        "SELECT state, latest_version, (SELECT count(*) FROM farm.ai_report_versions v "
        "WHERE v.report_id=r.report_id) FROM farm.ai_reports r WHERE report_id=%s",
        (first["report_id"],),
    ).fetchone() == ("FAILED", 1, 1)


def test_context_skips_zero_width_weather_windows(scene):
    s, c = scene, scene.c
    job = _claimed(s)
    at = _one(c, "SELECT (%s::date + 3)::timestamp AT TIME ZONE 'Asia/Shanghai'", (START,))
    c.execute("SET LOCAL session_replication_role=replica")  # 只为造数：跳过修订记录外键
    for version in (1, 2):  # 同一时刻的两个版本：第 1 版窗口宽度为 0
        c.execute(
            "INSERT INTO farm.alert_weather_source_versions(organization_id,station_id,version,"
            "observed_point_ids,location_proof,station_snapshot,record_id,updated_by,updated_at,revision_id,"
            "reason) VALUES(%s,%s,%s,ARRAY[gen_random_uuid()],'{}','{}',gen_random_uuid(),gen_random_uuid(),"
            "%s,gen_random_uuid(),'测试')",
            (s.org, s.station, version, at),
        )
    c.execute("SET LOCAL session_replication_role=origin")
    ctx = _call(c, s.org, "farm.ai_report_context", job["job_id"], job["lease_token"])
    windows = ctx["weather_versions"]
    assert [w["version"] for w in windows] == [2]
    assert all(w["from_ms"] < w["until_ms"] for w in windows)


def test_job_for_old_insured_period_cannot_read(scene):
    s, c = scene, scene.c
    job = _claimed(s)
    jid, token = job["job_id"], job["lease_token"]
    c.execute(
        "UPDATE farm.insurer_grants SET insured_from=insured_from+10, insured_until=insured_until+10 "
        "WHERE grant_id=%s",
        (s.grant,),
    )
    _raises(c, "RESOURCE_NOT_FOUND", s.org, "farm.ai_report_context", jid, token)
    since = int(
        _one(
            c, "SELECT extract(epoch FROM (%s::date)::timestamp AT TIME ZONE 'Asia/Shanghai')*1000", (START,)
        )
    )
    _raises(
        c,
        "RESOURCE_NOT_FOUND",
        s.org,
        "farm.ai_report_channel_rows",
        jid,
        token,
        s.pond,
        since,
        since + DAY_MS,
    )
    _raises(c, "VALIDATION_FAILED", s.org, "farm.ai_report_finish", jid, token, _version(s))


def test_job_of_revoked_grant_is_claimed_and_failed_not_left_pending(scene):
    s, c = scene, scene.c
    c.execute(
        "INSERT INTO farm.site_settings(station_id,organization_id,business_timezone,farm_enabled_at) "
        "VALUES(%s,%s,'Asia/Shanghai',clock_timestamp())",
        (s.station, s.org),
    )
    report = _enqueue(s)
    c.execute(
        "UPDATE farm.insurer_grants SET status='REVOKED', revoked_at=now() WHERE grant_id=%s", (s.grant,)
    )
    assert _in_scope(c, "ai-reports", s.org)  # 授权没了，但还有可领的任务
    job = _call(c, s.org, "farm.ai_report_claim")
    _raises(c, "RESOURCE_NOT_FOUND", s.org, "farm.ai_report_context", job["job_id"], job["lease_token"])
    _call(c, s.org, "farm.ai_report_fail", job["job_id"], job["lease_token"], "授权已失效", None)
    assert _state(c, report) == ("FAILED", "FAILED")
    assert not _in_scope(c, "ai-reports", s.org)
    # 没有未完成任务：之后的重新生成不会撞上唯一索引
    c.execute(
        "INSERT INTO farm.ai_report_jobs(report_id,organization_id,reason) VALUES(%s,%s,'ADMIN_REGENERATE')",
        (report, s.org),
    )


def test_runtime_task_scopes_differs_from_076_only_in_two_places():
    import difflib

    def fn(path):
        text = path.read_text()
        text = text[text.index("CREATE OR REPLACE FUNCTION farm.runtime_task_scopes(") :]
        return text[: text.index("END $$;")].splitlines()

    diff = [
        line
        for line in difflib.unified_diff(fn(NEXT / "076_insurer_alert_push.sql"), fn(UP), lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]
    names = "IF p_task IS NULL OR p_task NOT IN('quality-reports','lab-documents','evaluate','notifications',"
    names += "'weather','koi-routine'"
    assert diff == [
        "- " + names + ")",
        "+ " + names + ",",
        "+  'ai-reports')",
    ] + [line for line in diff if line.startswith("+  ") and line != "+  'ai-reports')"]
    added = "\n".join(line[1:] for line in diff[3:])
    assert added.startswith("  -- 095") and "WHEN 'ai-reports' THEN" in added and "ELSE" not in added
