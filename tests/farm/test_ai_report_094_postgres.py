"""承保基地 AI 分析报告第 1 期（SQL 094）：授权的保险期两栏和默认触发器、四张新表、upload_purpose 两个新值、
admin_rpc.insurer_grant_set_insured / company_ai_report_access_list / company_ai_report_access_set，以及回退。
前提：本地专用测试库（已执行到 next/077，并已提交线上的 090–093）。每个用例在一个事务内执行 094
（去掉 BEGIN/COMMIT）、造数，结束整体回滚。"""

from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_insurers_070_postgres import (
    DSN_FILE,
    ROOT,
    _act_as,
    _admin_user,
    _body,
    _cmd,
    _company,
    _create,
    _save_grant,
    _strip,
)

UP = ROOT / "sql/baseline/next/094_ai_report_core.sql"
DOWN = ROOT / "sql/baseline/next/rollback/094_ai_report_core_down.sql"
KB_DOWN = ROOT / "sql/baseline/next/rollback/090_kb_recognition_down.sql"
TABLES = ("ai_reports", "ai_report_jobs", "ai_report_versions", "company_ai_report_access",
          "company_ai_report_access_events")
SET = "SELECT admin_rpc.company_ai_report_access_set"
# 090（病虫害拍照识别，已在生产）之后的值表：094 回退要原样恢复成这六个
OLD_PURPOSES = ["POND_MAP", "ALERT_RULE_IMPORT", "LAB_REPORT", "QUALITY_REPORT", "REPORT_STANDARD_SOURCE",
                "KB_RECOGNITION"]


@contextmanager
def _tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            yield c
        finally:
            c.rollback()


def _up(c):
    c.execute("RESET ROLE")
    c.execute(_strip(UP.read_text()))


def _down(c):
    c.execute("RESET ROLE")
    c.execute(_strip(DOWN.read_text()))


def _one(c, sql, params=()):
    return c.execute(sql, params).fetchone()[0]


@pytest.fixture
def scene():
    """一家养殖公司、一个平台超管、一个普通后台成员、一家保险公司（094 还没执行）。"""
    with _tx() as c:
        farm = _company(c, "报告养殖")
        admin, session = _admin_user(c, "报告平台超管", platform=True)
        # _admin_user 的会话令牌摘要是固定值，同一事务里第二个账号的会话自己建
        plain = _one(c, "INSERT INTO iam.admin_users(login_name,display_name,password_hash,status) "
                        "VALUES(%s,'报告普通成员','$argon2id$local-094','ACTIVE') RETURNING user_id",
                     ("air094-" + uuid4().hex[:10],))
        plain_session = _one(
            c, "INSERT INTO iam.admin_sessions(session_family_id,user_id,token_hash,csrf_hash,"
               "idle_expires_at,absolute_expires_at,auth_time) VALUES(gen_random_uuid(),%s,%s,repeat('b',64),"
               "now()+interval '1 hour',now()+interval '1 day',now()) RETURNING session_id",
            (plain, uuid4().hex + uuid4().hex))
        _act_as(c, admin, session)
        insurer = _create(c, "报告保险" + uuid4().hex[:6])["insurer_id"]
        c.execute("RESET ROLE")
        yield SimpleNamespace(c=c, farm=farm, admin=admin, session=session, plain=plain,
                              plain_session=plain_session, insurer=insurer)


def _platform(s):
    _act_as(s.c, s.admin, s.session)


def _grant(s, valid_from="2026-11-17", valid_until="2027-11-16"):
    _platform(s)
    g = _save_grant(s.c, s.insurer, _body(s.farm, units=s.farm.units, categories=("READINGS", "DOCUMENTS"),
                                          valid_from=valid_from, valid_until=valid_until))
    s.c.execute("RESET ROLE")
    return g["grant_id"]


def _insured(c, grant):
    c.execute("RESET ROLE")
    return c.execute("SELECT insured_from, insured_until FROM farm.insurer_grants WHERE grant_id=%s",
                     (grant,)).fetchone()


def _audits(c, route):
    c.execute("RESET ROLE")
    return _one(c, "SELECT count(*) FROM iot.audit_logs WHERE action=%s", (route,))


def test_new_grant_gets_insured_period_from_validity_and_old_ones_stay_empty(scene):
    s, c = scene, scene.c
    old = _grant(s)
    _up(c)
    _up(c)  # 可重复执行
    new = _grant(s)
    assert _insured(c, old) == (None, None)
    assert _insured(c, new) == (date(2026, 11, 17), date(2027, 11, 16))
    # 两栏同空或同有、结束不早于开始
    for pair in (("2026-12-01", None), ("2026-12-02", "2026-12-01")):
        with pytest.raises(psycopg.errors.CheckViolation, match="insured_check"), c.transaction():
            c.execute("UPDATE farm.insurer_grants SET insured_from=%s, insured_until=%s WHERE grant_id=%s",
                      (*pair, new))


def test_set_insured_is_platform_only_audited_and_keeps_version(scene):
    s, c = scene, scene.c
    _up(c)
    g = _grant(s)
    version = _one(c, "SELECT version FROM farm.insurer_grants WHERE grant_id=%s", (g,))
    _platform(s)
    out = _one(c, "SELECT admin_rpc.insurer_grant_set_insured(%s,%s,%s,%s::jsonb)",
               (g, "2026-12-01", "2027-11-30", _cmd()))
    assert out == {"grant_id": g, "insured_from": "2026-12-01", "insured_until": "2027-11-30"}
    assert _insured(c, g) == (date(2026, 12, 1), date(2027, 11, 30))
    assert _one(c, "SELECT version FROM farm.insurer_grants WHERE grant_id=%s", (g,)) == version
    assert _audits(c, "insurer.grant.insured") == 1

    _platform(s)
    with pytest.raises(psycopg.Error, match="VALIDATION_FAILED"), c.transaction():
        c.execute("SELECT admin_rpc.insurer_grant_set_insured(%s,%s,%s,%s::jsonb)",
                  (g, "2027-01-02", "2027-01-01", _cmd()))
    c.execute("SELECT admin_rpc.insurer_grant_revoke(%s,%s,%s::jsonb)", (g, version, _cmd()))
    with pytest.raises(psycopg.Error, match="HUAI_REASON:CONFLICT"), c.transaction():
        c.execute("SELECT admin_rpc.insurer_grant_set_insured(%s,%s,%s,%s::jsonb)",
                  (g, "2026-12-05", "2027-12-04", _cmd()))

    _act_as(c, s.plain, s.plain_session)
    with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"), c.transaction():
        c.execute("SELECT admin_rpc.insurer_grant_set_insured(%s,%s,%s,%s::jsonb)",
                  (g, "2026-12-01", "2027-11-30", _cmd()))


def test_company_switch_defaults_off_keeps_events_and_checks_version(scene):
    s, c = scene, scene.c
    _up(c)
    org = s.farm.org
    _platform(s)
    before = _one(c, "SELECT admin_rpc.company_ai_report_access_list()")["items"]
    assert all(i["organization_id"] != org for i in before)
    with pytest.raises(psycopg.Error, match="SETTING_UNCHANGED"), c.transaction():
        c.execute(f"{SET}(%s,false,0,'关',%s::jsonb)", (org, _cmd()))
    on = _one(c, f"{SET}(%s,true,0,' 试用开通 ',%s::jsonb)", (org, _cmd()))
    assert (on["organization_id"], on["enabled"], on["version"]) == (org, True, 1)
    with pytest.raises(psycopg.Error, match="VERSION_CONFLICT"), c.transaction():
        c.execute(f"{SET}(%s,false,0,'关',%s::jsonb)", (org, _cmd()))
    off = _one(c, f"{SET}(%s,false,1,'到期关闭',%s::jsonb)", (org, _cmd()))
    assert (off["enabled"], off["version"]) == (False, 2)
    listed = [i for i in _one(c, "SELECT admin_rpc.company_ai_report_access_list()")["items"]
              if i["organization_id"] == org]
    assert [(i["enabled"], i["version"]) for i in listed] == [(False, 2)]
    with pytest.raises(psycopg.Error, match="RESOURCE_NOT_FOUND"), c.transaction():
        c.execute(f"{SET}(%s,true,0,'开',%s::jsonb)", (str(uuid4()), _cmd()))

    c.execute("RESET ROLE")
    events = c.execute("SELECT enabled_from, enabled_to, version, reason "
                       "FROM farm.company_ai_report_access_events "
                       "WHERE organization_id=%s ORDER BY event_id", (org,)).fetchall()
    assert events == [(False, True, 1, "试用开通"), (True, False, 2, "到期关闭")]
    assert _audits(c, "company.ai_report_access.update") == 2
    with pytest.raises(psycopg.Error, match="immutable"), c.transaction():
        c.execute("DELETE FROM farm.company_ai_report_access_events WHERE organization_id=%s", (org,))

    _act_as(c, s.plain, s.plain_session)
    for sql, params in (("SELECT admin_rpc.company_ai_report_access_list()", ()),
                        (f"{SET}(%s,true,2,'开',%s::jsonb)", (org, _cmd()))):
        with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"), c.transaction():
            c.execute(sql, params)


def test_runtime_cannot_touch_the_tables_and_versions_are_append_only(scene):
    c = scene.c
    _up(c)
    assert _one(c, "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                   "WHERE conname='media_assets_upload_purpose_check'").count("AI_REPORT_") == 2
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    for t in TABLES:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
            c.execute(f"SELECT 1 FROM farm.{t}")
    c.execute("RESET ROLE")
    for t in TABLES:
        assert _one(c, "SELECT relowner::regrole::text FROM pg_class WHERE oid=%s::regclass",
                    (f"farm.{t}",)) == "huahai_owner"
    trg = _one(c, "SELECT count(*) FROM pg_trigger WHERE tgrelid='farm.ai_report_versions'::regclass "
                  "AND tgfoid='farm.reject_history_mutation()'::regprocedure")
    assert trg == 1


def test_rollback_round_trip_and_guards(scene):
    s, c = scene, scene.c
    _up(c)
    # 有 AI 报告用途的文件时拒绝回退
    user = _one(c, "INSERT INTO farm.business_users(display_name,phone) VALUES('上传人',%s) "
                   "RETURNING user_id",
                ("+86139" + str(uuid4().int)[:8],))
    with c.transaction(force_rollback=True):
        c.execute("INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,content_type,"
                  "byte_size,upload_purpose) "
                  "VALUES(%s,%s,gen_random_uuid(),'application/pdf',1,'AI_REPORT_COMPANY')",
                  (s.farm.org, user))
        with pytest.raises(psycopg.Error, match="094 回退被拒绝"), c.transaction():
            _down(c)
    # 095 之后的函数还在时拒绝回退
    with c.transaction(force_rollback=True):
        c.execute("CREATE FUNCTION farm.ai_report_claim() RETURNS jsonb LANGUAGE sql "
                  "AS $$ SELECT NULL::jsonb FROM farm.ai_report_jobs LIMIT 1 $$")
        with pytest.raises(psycopg.Error, match="094 回退被拒绝"), c.transaction():
            _down(c)

    _down(c)
    _down(c)  # 可重复执行
    for t in TABLES:
        assert _one(c, "SELECT to_regclass(%s)", (f"farm.{t}",)) is None
    assert _one(c, "SELECT count(*) FROM information_schema.columns WHERE table_schema='farm' "
                   "AND table_name='insurer_grants' AND column_name IN ('insured_from','insured_until')") == 0
    assert _one(c, "SELECT count(*) FROM pg_proc WHERE proname IN ('insurer_grant_set_insured',"
                   "'company_ai_report_access_list','company_ai_report_access_set',"
                   "'insurer_grants_default_insured')") == 0
    purpose = _one(c, "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                      "WHERE conname='media_assets_upload_purpose_check'")
    assert "AI_REPORT_" not in purpose and all(p in purpose for p in OLD_PURPOSES)
    assert purpose.count("'") == 2 * len(OLD_PURPOSES)  # 恰好是 090 的六个值
    g = _grant(s)  # 回退后照常能建授权
    _up(c)
    assert _insured(c, g) == (None, None)
    assert _insured(c, _grant(s)) == (date(2026, 11, 17), date(2027, 11, 16))


def _media(c, org, user, purpose):
    """往 farm.media_assets 插一条指定用途的文件记录（CHECK 不认这个用途时抛 CheckViolation）。"""
    c.execute("INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,content_type,"
              "byte_size,upload_purpose) VALUES(%s,%s,gen_random_uuid(),'image/jpeg',1,%s)",
              (org, user, purpose))


def test_upload_purpose_check_keeps_kb_recognition_from_090(scene):
    """090 与 094 改同一个上传用途 CHECK：090 + 094 之后病虫害识别照片和 AI 报告文件都能写；
    094 回退后病虫害识别照片仍能写（回退恢复的是 090 的值表，不是 090 之前的五个值）。"""
    s, c = scene, scene.c
    assert _one(c, "SELECT to_regclass('farm.kb_recognition_jobs')") is not None, "本机库须已提交 090–093"
    user = _one(c, "INSERT INTO farm.business_users(display_name,phone) VALUES('上传人',%s) "
                   "RETURNING user_id",
                ("+86139" + str(uuid4().int)[:8],))
    _up(c)
    purpose = _one(c, "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                      "WHERE conname='media_assets_upload_purpose_check'")
    assert all(p in purpose for p in [*OLD_PURPOSES, "AI_REPORT_INSURER", "AI_REPORT_COMPANY"])
    with c.transaction(force_rollback=True):
        _media(c, s.farm.org, user, "KB_RECOGNITION")
        _media(c, s.farm.org, user, "AI_REPORT_INSURER")
        _media(c, s.farm.org, user, "AI_REPORT_COMPANY")
    _down(c)
    with c.transaction(force_rollback=True):
        _media(c, s.farm.org, user, "KB_RECOGNITION")
    with pytest.raises(psycopg.errors.CheckViolation), c.transaction():
        _media(c, s.farm.org, user, "AI_REPORT_INSURER")


def test_094_refuses_before_090(scene):
    """090 没执行（这里在事务里临时回退 090）时 094 拒绝执行，提示先执行 090–093。"""
    c = scene.c
    c.execute("RESET ROLE")
    c.execute(_strip(KB_DOWN.read_text()))
    assert _one(c, "SELECT to_regclass('farm.kb_recognition_jobs')") is None
    with pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState, match="先执行 090–093"), c.transaction():
        _up(c)
