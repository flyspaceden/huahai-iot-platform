"""承保基地 AI 分析报告第 1 期（SQL 080）：保险公司、养殖公司、后台的读取函数与重新生成。
前提：本地专用测试库（已执行到 next/077）。每个用例在一个事务内执行 078、080（去掉 BEGIN/COMMIT）、
直接往 078 的表里插一份 READY 报告和版本（不依赖 079），结束整体回滚。"""

import json
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from test_insurers_070_postgres import (
    DSN_FILE,
    ROOT,
    _act_as,
    _add_member,
    _admin_user,
    _body,
    _cmd,
    _company,
    _create,
    _person,
    _save_grant,
    _strip,
)

UP_078 = ROOT / "sql/baseline/next/078_ai_report_core.sql"
UP = ROOT / "sql/baseline/next/080_ai_report_access.sql"
DOWN = ROOT / "sql/baseline/next/rollback/080_ai_report_access_down.sql"
FUNCS = ("farm.insurer_ai_reports()", "farm.insurer_ai_report_asset(uuid)", "farm.company_ai_reports()",
         "farm.company_ai_report_asset_station(uuid)", "admin_rpc.insurer_ai_report_list(uuid)",
         "admin_rpc.insurer_ai_report_regenerate(uuid,jsonb)")
SHA = "a" * 64


def _one(c, sql, params=()):
    return c.execute(sql, params).fetchone()[0]


# 一看就是假的固定号码（事务结束整体回滚，不会留下）
PHONE_MEMBER, PHONE_OTHER, PHONE_FARMER = "+8613900000001", "+8613900000002", "+8613900000003"
CATEGORIES = ["READINGS", "DOCUMENTS", "WEATHER"]


@contextmanager
def _tx():
    if not DSN_FILE.exists():
        pytest.skip("专用本地PostgreSQL未配置")
    with psycopg.connect(DSN_FILE.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" and c.info.host == "127.0.0.1"
        try:
            c.execute(_strip(UP_078.read_text()))
            c.execute(_strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


def _owner(c):
    c.execute("RESET ROLE")


def _farm(c, *, actor="", org="", admin=""):
    """农事运行账号的会话上下文。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true),"
              "set_config('farm.admin_id',%s,true),set_config('farm.insurer_id','',true),"
              "set_config('farm.platform_super_admin','false',true)", (str(org), str(actor), str(admin)))


def _asset(c, org, uploader, purpose):
    return str(_one(c, "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,"
                       "content_type,byte_size,upload_purpose,upload_state) VALUES(%s,%s,gen_random_uuid(),"
                       "'application/pdf',1234,%s,'VERIFIED') RETURNING asset_id", (org, uploader, purpose)))


@pytest.fixture
def s():
    """养殖公司（两口塘）、平台超管、保险公司甲（一个人、一条含两口塘和“报告和检测资料”的授权）和乙（一个人），
    一位养殖公司成员；一份 READY 报告（两口塘），版本 1 带保险公司版和公司版两个文件。"""
    with _tx() as c:
        farm = _company(c, "报告养殖")
        admin, session = _admin_user(c, "报告平台超管", platform=True)
        _act_as(c, admin, session)
        insurer = _create(c, "报告保险甲" + uuid4().hex[:6])["insurer_id"]
        other = _create(c, "报告保险乙" + uuid4().hex[:6])["insurer_id"]
        member = str(_add_member(c, insurer, PHONE_MEMBER)["user_id"])
        other_member = str(_add_member(c, other, PHONE_OTHER)["user_id"])
        body = _body(farm, units=farm.units, categories=CATEGORIES)
        grant = _save_grant(c, insurer, body)["grant_id"]
        _owner(c)
        farmer = str(_person(c, PHONE_FARMER, company=farm.org))
        insured_from = _one(c, "SELECT insured_from FROM farm.insurer_grants WHERE grant_id=%s", (grant,))
        report = str(_one(
            c, "INSERT INTO farm.ai_reports(grant_id,insurer_id,organization_id,station_id,insured_from,"
               "period_kind,period_index,period_start,period_end,insurer_no,company_no,latest_version,state) "
               "VALUES(%s,%s,%s,%s,%s,'MONTH',1,%s,%s,%s,%s,1,'READY') RETURNING report_id",
            (grant, insurer, farm.org, farm.station, insured_from, insured_from,
             insured_from + timedelta(days=29),
             "AIR-M01-" + insured_from.strftime("%Y%m%d") + "-3FA9C1",
             "AIC-M01-" + insured_from.strftime("%Y%m%d") + "-0B12EF")))
        ins_asset = _asset(c, farm.org, farmer, "AI_REPORT_INSURER")
        com_asset = _asset(c, farm.org, farmer, "AI_REPORT_COMPANY")
        c.execute("INSERT INTO farm.ai_report_versions(report_id,version,content_sha256,payload,unit_ids,"
                  "insurer_asset_id,company_asset_id,insurer_pdf_sha256,company_pdf_sha256,data_cutoff_at) "
                  "VALUES(%s,1,%s,%s::jsonb,%s::uuid[],%s,%s,%s,%s,now())",
                  (report, SHA, json.dumps({"schema": "ai-report-facts-v1", "categories": CATEGORIES}),
                   farm.units, ins_asset, com_asset, SHA, SHA))
        yield SimpleNamespace(c=c, farm=farm, admin=admin, session=session, insurer=insurer, member=member,
                              other_member=other_member, grant=grant, body=body, farmer=farmer, report=report,
                              ins_asset=ins_asset, com_asset=com_asset)


def _platform(s, sql, params=()):
    _act_as(s.c, s.admin, s.session)
    try:
        return _one(s.c, sql, params)
    finally:
        _owner(s.c)


def _grant_version(s):
    _owner(s.c)
    return _one(s.c, "SELECT version FROM farm.insurer_grants WHERE grant_id=%s", (s.grant,))


def _resave(s, **change):
    body = {**s.body, **change}
    _platform(s, "SELECT admin_rpc.insurer_grant_save(%s,%s,%s::jsonb,%s,%s::jsonb)",
              (s.insurer, s.grant, json.dumps(body), _grant_version(s), _cmd()))


def _insurer_view(s, who):
    _farm(s.c, actor=who)
    listed = _one(s.c, "SELECT farm.insurer_ai_reports()")
    asset = _one(s.c, "SELECT farm.insurer_ai_report_asset(%s)", (s.report,))
    _owner(s.c)
    return listed, asset


def test_insurer_sees_a_report_only_while_everything_still_holds(s):
    listed, asset = _insurer_view(s, s.member)
    assert [r["report_id"] for r in listed["reports"]] == [s.report]
    assert listed["reports"][0]["insurer_no"].startswith("AIR-M01-") and listed["reports"][0]["version"] == 1
    assert [(g["grant_id"], g["station_id"]) for g in listed["grants"]] == [(s.grant, s.farm.station)]
    assert asset == {"asset_id": s.ins_asset, "organization_id": s.farm.org,
                     "content_type": "application/pdf", "byte_size": 1234}

    c = s.c
    breakers = {
        "关掉报告和检测资料": lambda: _resave(s, categories=["READINGS", "WEATHER"]),
        "关掉气象（报告里的一节）": lambda: _resave(s, categories=["READINGS", "DOCUMENTS"]),
        "去掉一口塘": lambda: _resave(s, scope={"mode": "UNITS", "unit_ids": s.farm.units[:1],
                                               "station_ids": []}),
        "授权到期": lambda: c.execute("UPDATE farm.insurer_grants SET valid_from=now()-interval '2 days',"
                                     "valid_until=now()-interval '1 hour' WHERE grant_id=%s", (s.grant,)),
        "收回": lambda: _platform(s, "SELECT admin_rpc.insurer_grant_revoke(%s,%s,%s::jsonb)",
                                 (s.grant, _grant_version(s), _cmd())),
        "改了保险期": lambda: _platform(s, "SELECT admin_rpc.insurer_grant_set_insured(%s,%s,%s,%s::jsonb)",
                                     (s.grant, "2027-03-01", "2028-02-29", _cmd())),
    }
    for name, break_it in breakers.items():
        with c.transaction(force_rollback=True):
            _owner(c)
            break_it()
            listed, asset = _insurer_view(s, s.member)
            assert listed["reports"] == [], name
            assert asset is None, name
    # 都恢复后又能看到
    assert _insurer_view(s, s.member)[1] is not None


def test_other_insurer_display_account_and_company_member_get_nothing(s):
    listed, asset = _insurer_view(s, s.other_member)
    assert listed == {"grants": [], "reports": []} and asset is None
    # 大屏幕账号：actor 为空，只有 farm.admin_id
    _farm(s.c, admin=s.admin)
    assert _one(s.c, "SELECT farm.insurer_ai_reports()") == {"grants": [], "reports": []}
    assert _one(s.c, "SELECT farm.insurer_ai_report_asset(%s)", (s.report,)) is None
    # 养殖公司的人不是保险人员
    assert _insurer_view(s, s.farmer) == ({"grants": [], "reports": []}, None)


def test_company_sees_only_its_company_version_and_only_when_enabled(s):
    c = s.c
    _farm(c, actor=s.farmer, org=s.farm.org)
    assert _one(c, "SELECT farm.company_ai_reports()") == {"enabled": False, "items": []}
    assert _one(c, "SELECT farm.company_ai_report_asset_station(%s)", (s.com_asset,)) is None

    _platform(s, "SELECT admin_rpc.company_ai_report_access_set(%s,true,0,'试用开通',%s::jsonb)",
              (s.farm.org, _cmd()))
    _farm(c, actor=s.farmer, org=s.farm.org)
    got = _one(c, "SELECT farm.company_ai_reports()")
    assert got["enabled"] is True
    assert [(i["report_id"], i["asset_id"], i["station_id"]) for i in got["items"]] == [
        (s.report, s.com_asset, s.farm.station)]
    assert got["items"][0]["company_no"].startswith("AIC-M01-")
    text = json.dumps(got)
    assert not any(k in text for k in ("insurer", "grant", "AIR-", s.insurer, s.grant, s.ins_asset))
    assert str(_one(c, "SELECT farm.company_ai_report_asset_station(%s)", (s.com_asset,))) == s.farm.station
    # 保险公司版的文件编号拿不到
    assert _one(c, "SELECT farm.company_ai_report_asset_station(%s)", (s.ins_asset,)) is None

    # 保险人员带着公司上下文也拿不到（不是这家公司的成员）
    _farm(c, actor=s.member, org=s.farm.org)
    assert _one(c, "SELECT farm.company_ai_reports()") == {"enabled": False, "items": []}
    assert _one(c, "SELECT farm.company_ai_report_asset_station(%s)", (s.com_asset,)) is None
    _owner(c)


def test_regenerate_makes_one_open_job_and_admin_list_shows_it(s):
    out = _platform(s, "SELECT admin_rpc.insurer_ai_report_regenerate(%s,%s::jsonb)", (s.report, _cmd()))
    assert out["report_id"] == s.report and out["state"] == "PENDING"
    _act_as(s.c, s.admin, s.session)
    with pytest.raises(psycopg.Error, match="HUAI_REASON:CONFLICT"), s.c.transaction():
        s.c.execute("SELECT admin_rpc.insurer_ai_report_regenerate(%s,%s::jsonb)", (s.report, _cmd()))
    _owner(s.c)
    assert s.c.execute("SELECT reason, status FROM farm.ai_report_jobs WHERE report_id=%s",
                       (s.report,)).fetchall() == [("ADMIN_REGENERATE", "PENDING")]
    assert _one(s.c, "SELECT count(*) FROM iot.audit_logs WHERE action='insurer.ai_report.regenerate'") == 1

    listed = _platform(s, "SELECT admin_rpc.insurer_ai_report_list(%s)", (s.insurer,))
    assert [g["grant_id"] for g in listed["grants"]] == [s.grant]
    [r] = listed["reports"]
    assert (r["report_id"], r["state"], r["latest_version"], r["job_status"], r["has_company_version"]) == (
        s.report, "PENDING", 1, "PENDING", True)
    # 重新生成期间旧版照常可见（保险公司和养殖公司都是）
    listed, asset = _insurer_view(s, s.member)
    assert [(r["report_id"], r["version"]) for r in listed["reports"]] == [(s.report, 1)]
    assert asset["asset_id"] == s.ins_asset
    _platform(s, "SELECT admin_rpc.company_ai_report_access_set(%s,true,0,'试用开通',%s::jsonb)",
              (s.farm.org, _cmd()))
    _farm(s.c, actor=s.farmer, org=s.farm.org)
    assert [i["asset_id"] for i in _one(s.c, "SELECT farm.company_ai_reports()")["items"]] == [s.com_asset]
    assert str(_one(s.c, "SELECT farm.company_ai_report_asset_station(%s)", (s.com_asset,))) == s.farm.station
    _owner(s.c)


def test_runtime_cannot_call_admin_functions_and_rollback_round_trip(s):
    c = s.c
    _farm(c, actor=s.member)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
        c.execute("SELECT admin_rpc.insurer_ai_report_list(%s)", (s.insurer,))
    _owner(c)
    for _ in range(2):  # 可重复执行
        c.execute(_strip(DOWN.read_text()))
    for f in FUNCS:
        assert _one(c, "SELECT to_regprocedure(%s)", (f,)) is None, f
    c.execute(_strip(UP.read_text()))
    assert _insurer_view(s, s.member)[1]["asset_id"] == s.ins_asset
