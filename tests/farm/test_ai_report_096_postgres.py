"""承保基地 AI 分析报告第 1 期（SQL 096）：保险公司、平台预览、养殖公司、后台的读取函数与重新生成。
前提：本地专用测试库（已执行到 next/077，并已提交 090–093）。每个用例在一个事务内执行 094、096（去掉 BEGIN/COMMIT）、
直接往 094 的表里插一份 READY 报告和版本（不依赖 095），结束整体回滚。"""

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

UP_094 = ROOT / "sql/baseline/next/094_ai_report_core.sql"
UP = ROOT / "sql/baseline/next/096_ai_report_access.sql"
DOWN = ROOT / "sql/baseline/next/rollback/096_ai_report_access_down.sql"
UP_116 = ROOT / "sql/baseline/next/116_ai_report_unit_access.sql"
DOWN_116 = ROOT / "sql/baseline/next/rollback/116_ai_report_unit_access_down.sql"
FUNCS = ("farm.insurer_ai_reports()", "farm.insurer_ai_report_asset(uuid)",
         "farm.insurer_ai_reports_preview(uuid)", "farm.insurer_ai_report_asset_preview(uuid,uuid)",
         "farm.insurer_ai_reports_of(uuid)",
         "farm.insurer_ai_report_asset_of(uuid,uuid)", "farm.insurer_ai_report_visible(uuid)",
         "farm.ai_report_preview_insurer(uuid)", "farm.company_ai_reports()",
         "farm.company_ai_report_asset_station(uuid)", "farm.company_ai_report_picked()",
         "farm.ai_report_member_company()", "admin_rpc.insurer_ai_report_list(uuid)",
         "admin_rpc.insurer_ai_report_regenerate(uuid,jsonb)")
# 不授给任何角色的内部函数：农事运行账号不能直接调用
INTERNAL = ("farm.insurer_ai_reports_of(uuid)", "farm.insurer_ai_report_asset_of(uuid,uuid)",
            "farm.insurer_ai_report_visible(uuid)", "farm.ai_report_preview_insurer(uuid)",
            "farm.company_ai_report_picked()", "farm.ai_report_member_company()")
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
            c.execute(_strip(UP_094.read_text()))
            c.execute(_strip(UP.read_text()))
            yield c
        finally:
            c.rollback()


def _owner(c):
    c.execute("RESET ROLE")


def _farm(c, *, actor="", org="", admin="", platform=False):
    """农事运行账号的会话上下文。
    platform=True 即运行时核验过电脑会话的平台超管（见 insurer_access._preview_actor）。"""
    c.execute("RESET ROLE")
    c.execute("SET LOCAL ROLE huahai_farm_runtime")
    c.execute("SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true),"
              "set_config('farm.admin_id',%s,true),set_config('farm.insurer_id','',true),"
              "set_config('farm.platform_super_admin',%s,true)",
              (str(org), str(actor), str(admin), "true" if platform else "false"))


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
        yield SimpleNamespace(c=c, farm=farm, admin=admin, session=session, insurer=insurer, other=other,
                              member=member, other_member=other_member, grant=grant, body=body, farmer=farmer,
                              report=report, ins_asset=ins_asset, com_asset=com_asset)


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


def _insurer_view(s, who, report=None):
    _farm(s.c, actor=who)
    listed = _one(s.c, "SELECT farm.insurer_ai_reports()")
    asset = _one(s.c, "SELECT farm.insurer_ai_report_asset(%s)", (report or s.report,))
    _owner(s.c)
    return listed, asset


def _preview_view(s, insurer, report=None, **ctx):
    """平台预览：默认是运行时给平台超管设的上下文（不带业务身份、带电脑会话、platform_super_admin=true）。"""
    _farm(s.c, **(ctx or {"admin": s.admin, "platform": True}))
    listed = _one(s.c, "SELECT farm.insurer_ai_reports_preview(%s)", (insurer,))
    asset = _one(s.c, "SELECT farm.insurer_ai_report_asset_preview(%s,%s)", (insurer, report or s.report))
    _owner(s.c)
    return listed, asset


def _add_report(s, grant, insurer, *, start_offset=0, index=1, created_at="now()", report_created_at="now()",
                state="READY", versioned=True):
    """往 grant 上直接插一份报告：保险起始日取授权此刻的，窗口从它起 start_offset 天起 30 天；
    versioned 时再插带两份文件的版本 1，否则 latest_version 为空（PENDING / EMPTY / FAILED 那样）。"""
    c = s.c
    _owner(c)
    insured_from = _one(c, "SELECT insured_from FROM farm.insurer_grants WHERE grant_id=%s", (grant,))
    start = insured_from + timedelta(days=start_offset)
    tag = start.strftime("%Y%m%d")
    report = str(_one(
        c, "INSERT INTO farm.ai_reports(grant_id,insurer_id,organization_id,station_id,insured_from,"
           "period_kind,period_index,period_start,period_end,insurer_no,company_no,latest_version,state,"
           f"created_at) VALUES(%s,%s,%s,%s,%s,'MONTH',%s,%s,%s,%s,%s,%s,%s,{report_created_at}) "
           "RETURNING report_id",
        (grant, insurer, s.farm.org, s.farm.station, insured_from, index, start, start + timedelta(days=29),
         f"AIR-M{index:02d}-{tag}-{uuid4().hex[:6].upper()}",
         f"AIC-M{index:02d}-{tag}-{uuid4().hex[:6].upper()}", 1 if versioned else None, state)))
    if not versioned:
        return SimpleNamespace(report=report, ins_asset=None, com_asset=None)
    ins_asset = _asset(c, s.farm.org, s.farmer, "AI_REPORT_INSURER")
    com_asset = _asset(c, s.farm.org, s.farmer, "AI_REPORT_COMPANY")
    c.execute("INSERT INTO farm.ai_report_versions(report_id,version,content_sha256,payload,unit_ids,"
              "insurer_asset_id,company_asset_id,insurer_pdf_sha256,company_pdf_sha256,data_cutoff_at,"
              f"created_at) VALUES(%s,1,%s,%s::jsonb,%s::uuid[],%s,%s,%s,%s,now(),{created_at})",
              (report, SHA, json.dumps({"schema": "ai-report-facts-v1", "categories": CATEGORIES}),
               s.farm.units, ins_asset, com_asset, SHA, SHA))
    return SimpleNamespace(report=report, ins_asset=ins_asset, com_asset=com_asset)


def _regenerate(s, report, version, *, created_at="now() + interval '2 hours'", company=True):
    """模拟重新生成：给 report 加一版（新的两份文件，company=False 时不带公司版），latest_version 指过去。"""
    c = s.c
    _owner(c)
    ins_asset = _asset(c, s.farm.org, s.farmer, "AI_REPORT_INSURER")
    com_asset = _asset(c, s.farm.org, s.farmer, "AI_REPORT_COMPANY") if company else None
    c.execute("INSERT INTO farm.ai_report_versions(report_id,version,content_sha256,payload,unit_ids,"
              "insurer_asset_id,company_asset_id,insurer_pdf_sha256,company_pdf_sha256,data_cutoff_at,"
              f"created_at) VALUES(%s,%s,%s,%s::jsonb,%s::uuid[],%s,%s,%s,%s,now(),{created_at})",
              (report, version, str(version) * 64,
               json.dumps({"schema": "ai-report-facts-v1", "categories": CATEGORIES}),
               s.farm.units, ins_asset, com_asset, SHA, SHA if company else None))
    c.execute("UPDATE farm.ai_reports SET latest_version=%s,state='READY' WHERE report_id=%s",
              (version, report))
    return SimpleNamespace(ins_asset=ins_asset, com_asset=com_asset)


def _shift_insured(s, grant, days):
    """平台把 grant 的保险期整体推后 days 天，返回新的保险起始日。"""
    _owner(s.c)
    f = _one(s.c, "SELECT insured_from FROM farm.insurer_grants WHERE grant_id=%s", (grant,))
    new_from = f + timedelta(days=days)
    _platform(s, "SELECT admin_rpc.insurer_grant_set_insured(%s,%s,%s,%s::jsonb)",
              (grant, new_from.isoformat(), (new_from + timedelta(days=364)).isoformat(), _cmd()))
    return new_from


def _second_grant(s):
    """保险公司乙在同一基地上也有一条授权（同样两口塘、同样种类）。"""
    _act_as(s.c, s.admin, s.session)
    grant = _save_grant(s.c, s.other, s.body)["grant_id"]
    _owner(s.c)
    return grant


def _company_view(s, *assets):
    _farm(s.c, actor=s.farmer, org=s.farm.org)
    listed = _one(s.c, "SELECT farm.company_ai_reports()")
    files = [_one(s.c, "SELECT farm.company_ai_report_asset_station(%s)", (a,)) for a in assets]
    _owner(s.c)
    return listed, [None if f is None else str(f) for f in files]


def _enable_company(s):
    _platform(s, "SELECT admin_rpc.company_ai_report_access_set(%s,true,0,'试用开通',%s::jsonb)",
              (s.farm.org, _cmd()))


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
            # 平台预览看到的和这家保险公司的人完全一样
            assert _preview_view(s, s.insurer) == (listed, asset), name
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
    # 116 依赖 096：库里已执行 116 时先回退它（没执行时是空操作），096 回来后再恢复
    c.execute(_strip(DOWN_116.read_text()))
    for _ in range(2):  # 可重复执行
        c.execute(_strip(DOWN.read_text()))
    for f in FUNCS:
        assert _one(c, "SELECT to_regprocedure(%s)", (f,)) is None, f
    c.execute(_strip(UP.read_text()))
    c.execute(_strip(UP_116.read_text()))
    assert _insurer_view(s, s.member)[1]["asset_id"] == s.ins_asset
    assert _preview_view(s, s.insurer)[1]["asset_id"] == s.ins_asset


def test_internal_functions_are_not_granted_to_runtime(s):
    c = s.c
    for f in INTERNAL:
        assert _one(c, "SELECT has_function_privilege('huahai_farm_runtime',%s,'EXECUTE')", (f,)) is False, f
        assert _one(c, "SELECT has_function_privilege('public', %s, 'EXECUTE')", (f,)) is False, f
    _farm(c, actor=s.member)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
        c.execute("SELECT * FROM farm.insurer_ai_report_visible(%s)", (s.insurer,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
        c.execute("SELECT farm.insurer_ai_reports_of(%s)", (s.insurer,))
    _owner(c)


def test_platform_preview_sees_exactly_what_the_insurer_sees(s):
    mine = _insurer_view(s, s.member)
    assert mine[1] is not None and [r["report_id"] for r in mine[0]["reports"]] == [s.report]
    assert _preview_view(s, s.insurer) == mine
    # 预览保险公司乙：乙没有授权，什么都没有；甲的报告文件也拿不到
    empty = ({"grants": [], "reports": []}, None)
    assert _preview_view(s, s.other) == _insurer_view(s, s.other_member) == empty
    # 乙也有了自己的授权和报告：预览乙只见乙那份，预览甲只见甲那份
    grant2 = _second_grant(s)
    r2 = _add_report(s, grant2, s.other)
    assert _preview_view(s, s.other, r2.report) == _insurer_view(s, s.other_member, r2.report)
    assert [r["report_id"] for r in _preview_view(s, s.other)[0]["reports"]] == [r2.report]
    assert _preview_view(s, s.other, r2.report)[1]["asset_id"] == r2.ins_asset
    assert _preview_view(s, s.other, s.report)[1] is None
    assert [r["report_id"] for r in _preview_view(s, s.insurer)[0]["reports"]] == [s.report]
    assert _preview_view(s, s.insurer, r2.report)[1] is None
    # 保险公司停用：预览什么都没有
    with s.c.transaction(force_rollback=True):
        _owner(s.c)
        s.c.execute("UPDATE farm.insurers SET status='SUSPENDED' WHERE insurer_id=%s", (s.insurer,))
        assert _preview_view(s, s.insurer) == ({"grants": [], "reports": []}, None)


def test_non_platform_callers_cannot_use_preview(s):
    empty = ({"grants": [], "reports": []}, None)
    # 保险公司乙的人、保险公司甲自己的人（不带平台上下文）、养殖公司成员、
    # 大屏幕账号（只有 admin_id）：都拿不到
    assert _preview_view(s, s.insurer, actor=s.other_member) == empty
    assert _preview_view(s, s.insurer, actor=s.member) == empty
    assert _preview_view(s, s.insurer, actor=s.farmer, org=s.farm.org) == empty
    assert _preview_view(s, s.insurer, admin=s.admin) == empty
    # platform_super_admin=true 但没有电脑会话（admin_id 为空）也不行
    assert _preview_view(s, s.insurer, actor=s.other_member, platform=True) == empty
    # 不存在的保险公司
    assert _preview_view(s, str(uuid4())) == empty


def test_company_sees_one_entry_per_window_even_with_two_insurers(s):
    _enable_company(s)
    grant2 = _second_grant(s)
    # 乙在这个基地的报告行建得更晚（哪怕它的版本更新）→ 甲那一串占住窗口，公司只看到甲那份
    with s.c.transaction(force_rollback=True):
        r2 = _add_report(s, grant2, s.other, report_created_at="now() + interval '1 minute'",
                         created_at="now() + interval '1 hour'")
        listed, files = _company_view(s, s.com_asset, r2.com_asset)
        assert [(i["report_id"], i["asset_id"]) for i in listed["items"]] == [(s.report, s.com_asset)]
        assert files == [s.farm.station, None]   # 没被选中那份的公司版文件拿不到
        text = json.dumps(listed)
        hidden = ("insurer", "grant", "AIR-", r2.report, r2.com_asset, s.insurer, s.other, s.grant, grant2)
        assert not any(k in text for k in hidden)
        # 保险公司一侧不变：各看各的
        assert [r["report_id"] for r in _insurer_view(s, s.member)[0]["reports"]] == [s.report]
        theirs = _insurer_view(s, s.other_member, r2.report)
        assert [r["report_id"] for r in theirs[0]["reports"]] == [r2.report]
        assert _insurer_view(s, s.member)[1]["asset_id"] == s.ins_asset
        assert _insurer_view(s, s.other_member, r2.report)[1]["asset_id"] == r2.ins_asset
    # 乙在这个基地的报告行建得更早 → 乙那一串占住窗口
    with s.c.transaction(force_rollback=True):
        r2 = _add_report(s, grant2, s.other, report_created_at="now() - interval '1 hour'")
        listed, files = _company_view(s, r2.com_asset, s.com_asset)
        assert [i["report_id"] for i in listed["items"]] == [r2.report]
        assert files == [s.farm.station, None]
    # 同时刻 → grant_id 小的那条授权在前（结果确定）
    with s.c.transaction(force_rollback=True):
        r2 = _add_report(s, grant2, s.other)
        low, high = sorted([(s.grant, s.report, s.com_asset), (grant2, r2.report, r2.com_asset)])
        listed, files = _company_view(s, low[2], high[2])
        assert [(i["report_id"], i["asset_id"]) for i in listed["items"]] == [low[1:]]
        assert files == [s.farm.station, None]


def test_unversioned_earlier_report_still_occupies_its_window(s):
    _enable_company(s)
    grant2 = _second_grant(s)
    # 甲第 2 个月没生成成功（FAILED、没有版本），乙同一窗口出了 → 公司这个窗口什么都没有
    a2 = _add_report(s, s.grant, s.insurer, start_offset=30, index=2, state="FAILED", versioned=False,
                     report_created_at="now() + interval '2 minutes'")
    b2 = _add_report(s, grant2, s.other, start_offset=30, index=2,
                     report_created_at="now() + interval '3 minutes'")
    listed, files = _company_view(s, b2.com_asset)
    assert [i["report_id"] for i in listed["items"]] == [s.report] and files == [None]
    # 后台重新生成甲第 2 个月、有了版本 → 公司看到甲的，乙的还是 NULL（占位没变）
    v = _regenerate(s, a2.report, 1)
    listed, files = _company_view(s, v.com_asset, b2.com_asset)
    assert sorted(i["report_id"] for i in listed["items"]) == sorted([s.report, a2.report])
    assert files == [s.farm.station, None]


def test_offset_insured_periods_show_only_the_earlier_series(s):
    _enable_company(s)
    grant2 = _second_grant(s)
    later = "now() + interval '1 minute'"
    # 甲：第 1 个月 [f, f+29]（夹具）、第 2 个月 [f+30, f+59]；乙保险期晚 15 天：[f+15, f+44]、[f+45, f+74]
    _shift_insured(s, grant2, 15)
    a2 = _add_report(s, s.grant, s.insurer, start_offset=30, index=2, report_created_at=later)
    b1 = _add_report(s, grant2, s.other, report_created_at=later)
    b2 = _add_report(s, grant2, s.other, start_offset=30, index=2, report_created_at=later)
    # 乙那边自己照常看得到（保险公司一侧不受影响）
    assert len(_insurer_view(s, s.other_member, b1.report)[0]["reports"]) == 2
    listed, files = _company_view(s, s.com_asset, a2.com_asset, b1.com_asset, b2.com_asset)
    assert sorted(i["report_id"] for i in listed["items"]) == sorted([s.report, a2.report])
    assert files == [s.farm.station, s.farm.station, None, None]
    # 甲这一串停了（没有第 3 个月）：乙第 3 个月 [f+75, f+104] 不与甲任何一期重叠 → 出现
    b3 = _add_report(s, grant2, s.other, start_offset=60, index=3, report_created_at=later)
    listed, files = _company_view(s, b3.com_asset, b2.com_asset)
    assert sorted(i["report_id"] for i in listed["items"]) == sorted([s.report, a2.report, b3.report])
    assert files == [s.farm.station, None]
    # 两头都算重叠：乙一期正好从甲第 2 个月最后一天开始 → 不出现
    b_edge = _add_report(s, grant2, s.other, start_offset=44, index=4, report_created_at=later)
    assert _company_view(s, b_edge.com_asset)[1] == [None]


def test_regenerating_never_switches_the_company_pick(s):
    _enable_company(s)
    grant2 = _second_grant(s)
    r2 = _add_report(s, grant2, s.other, report_created_at="now() + interval '1 minute'")
    assert _company_view(s, s.com_asset, r2.com_asset)[1] == [s.farm.station, None]
    # 重新生成没被选中的乙那份（新版更晚）：公司看到的 report_id、文件都不变；乙的新文件也拿不到
    v2 = _regenerate(s, r2.report, 2)
    listed, files = _company_view(s, s.com_asset, r2.com_asset, v2.com_asset)
    shown = [(i["report_id"], i["asset_id"], i["version"]) for i in listed["items"]]
    assert shown == [(s.report, s.com_asset, 1)]
    assert files == [s.farm.station, None, None]
    # 乙的保险公司那边看到的是新版
    theirs = _insurer_view(s, s.other_member, r2.report)
    assert theirs[0]["reports"][0]["version"] == 2 and theirs[1]["asset_id"] == v2.ins_asset
    # 重新生成被选中的甲那份：还是这份，显示它的新版
    v3 = _regenerate(s, s.report, 2, created_at="now() + interval '3 hours'")
    listed, files = _company_view(s, v3.com_asset, s.com_asset, v2.com_asset)
    shown = [(i["report_id"], i["asset_id"], i["version"]) for i in listed["items"]]
    assert shown == [(s.report, v3.com_asset, 2)]
    assert files == [s.farm.station, None, None]
    # 甲重新生成出的新版不带公司版：这个窗口对公司不显示，也不换乙顶上
    _regenerate(s, s.report, 3, created_at="now() + interval '4 hours'", company=False)
    assert _company_view(s, v3.com_asset, v2.com_asset) == ({"enabled": True, "items": []}, [None, None])


def test_changed_insured_period_drops_old_series_on_company_side(s):
    _enable_company(s)
    grant2 = _second_grant(s)
    later = "now() + interval '1 minute'"
    # 甲第 1 个月 [f, f+29] 先建；乙同窗口后建 → 被甲占住
    b1 = _add_report(s, grant2, s.other, report_created_at=later)
    assert _company_view(s, s.com_asset, b1.com_asset)[1] == [s.farm.station, None]
    # 平台把甲的保险期改晚 15 天：甲旧保险期那份对公司消失（同保险公司一侧），
    # 甲不再有当前保险期的报告行、不再占位 → 乙第 1 个月出现
    _shift_insured(s, s.grant, 15)
    listed, files = _company_view(s, s.com_asset, b1.com_asset)
    assert [i["report_id"] for i in listed["items"]] == [b1.report]
    assert files == [None, s.farm.station]
    assert _insurer_view(s, s.member)[0]["reports"] == []
    # 甲新保险期第 1 个月 [f+15, f+44]：甲的排位按新保险期最早一行算，晚于乙 → 与乙重叠的这期被乙占住
    a1 = _add_report(s, s.grant, s.insurer, report_created_at="now() + interval '2 minutes'")
    listed, files = _company_view(s, a1.com_asset, b1.com_asset, s.com_asset)
    assert [i["report_id"] for i in listed["items"]] == [b1.report]
    assert files == [None, s.farm.station, None]
    # 保险公司甲那边看得到新保险期这份
    assert [r["report_id"] for r in _insurer_view(s, s.member, a1.report)[0]["reports"]] == [a1.report]


def test_company_keeps_different_windows_apart(s):
    _enable_company(s)
    grant2 = _second_grant(s)
    r2 = _add_report(s, grant2, s.other, start_offset=30, index=2)
    listed, files = _company_view(s, s.com_asset, r2.com_asset)
    assert sorted(i["report_id"] for i in listed["items"]) == sorted([s.report, r2.report])
    assert files == [s.farm.station, s.farm.station]
    # 不开通时什么都没有
    with s.c.transaction(force_rollback=True):
        _platform(s, "SELECT admin_rpc.company_ai_report_access_set(%s,false,1,'停用',%s::jsonb)",
                  (s.farm.org, _cmd()))
        assert _company_view(s, s.com_asset, r2.com_asset) == ({"enabled": False, "items": []}, [None, None])


def test_116_picked_any_matches_096_picked_when_switch_on(s):
    """116 的 company_ai_report_picked_any() 抄的是 096 company_ai_report_picked() 的排位：
    开关开着时两者结果必须一样（两家保险公司窗口重叠 + 一个不重叠的后续窗口）。
    内部函数不授运行账号，这里用属主连接带上公司会话设置来调。"""
    _owner(s.c)
    s.c.execute(_strip(UP_116.read_text()))
    _enable_company(s)
    grant2 = _second_grant(s)
    # 排位看每份授权最早一份报告的时间：两份都要晚于第一家，否则同一时刻，谁在前看随机编号
    after = "now() + interval '1 minute'"
    overlapped = _add_report(s, grant2, s.other, report_created_at=after)
    later = _add_report(s, grant2, s.other, start_offset=60, index=3, report_created_at=after)
    _owner(s.c)
    s.c.execute("SELECT set_config('farm.organization_id',%s,true),set_config('farm.actor_id',%s,true),"
                "set_config('farm.insurer_id','',true)", (str(s.farm.org), str(s.farmer)))

    def rows(fn):
        return s.c.execute(f"SELECT report_id::text, version FROM farm.{fn}() ORDER BY 1").fetchall()

    picked = rows("company_ai_report_picked")
    assert sorted(r[0] for r in picked) == sorted([s.report, later.report])
    assert overlapped.report not in {r[0] for r in picked}
    assert rows("company_ai_report_picked_any") == picked
