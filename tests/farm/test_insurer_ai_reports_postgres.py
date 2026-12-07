"""承保基地 AI 分析报告第 1 期 Task 13：保险公司的报告列表、文件凭据与下载（/insurer/ai-reports…）。
可见性全部由 096 的库函数判；这里验接口层的分组、下一期、凭据核对，以及每一种失去查看资格的情况。
前提：本地专用测试库（已执行 070–077、094、096；不需要 095）。
报告不走生成任务，用属主连接直接插（seed_ready_report）。

供 Task 14 复用：
- seed_ready_report(ins, grant_id, *, units, pdf, …, company_pdf=None) → report_id（SeededReport：str 子类，
  另带 .insurer_asset / .company_asset 两个文件编号）；
- regrant(ins, grant_id, units, categories)。"""

import hashlib
import json
from datetime import date, timedelta
from uuid import uuid4

import psycopg
from insurer_scene import (  # noqa: F401
    _save_grant,
    grant,
    ins,
    leave_admin,
    platform,
    revoke,
    scene,
    second_insurer_client,
    set_insured_in,
)
from people_scene import OWNER_DSN
from test_insurer_media_postgres import _photo
from test_insurers_070_postgres import _act_as

INS = "/api/iot/farm/v1/insurer"
# 一段已结束的保险期：起于 25 天前、止于前天，只有一期且已到生成时间（下一期为 null）。
# 注意：seed_ready_report 默认 insured=None（沿用授权当前的保险期），要这段须显式传 insured=PAST。
PAST = (date.today() - timedelta(days=25), date.today() - timedelta(days=2))


class SeededReport(str):
    """seed_ready_report 的返回：本身就是 report_id（旧用例照常当字符串用），
    另带保险公司版 / 公司版的文件编号（没登记公司版时 company_asset 为 None）。"""

    insurer_asset: str
    company_asset: str | None


def _owner():
    return psycopg.connect(OWNER_DSN.read_text().strip())


def seed_ready_report(
    ins, grant_id, *, units, pdf, kind="MONTH", index=1,  # noqa: F811
    categories=None, insured=None, station=None, version=1, company_pdf=None,
):
    """不走生成任务，用属主连接直接插一份 READY 报告：
    报告行 + 第 version 版（快照带 categories）+ 保险公司版 PDF。
    - insured：默认 None = 沿用授权当前的保险期（grant 不传 insured 时是有效期推出的默认值，
      第 1 期通常尚未到期、列表里会有 upcoming）；给了 (起, 止)（如 PAST）就先把授权的保险期改成它；
    - 报告期 = 保险期第 index 期（只支持 MONTH 的推算；QUARTER / YEAR 直接用整个保险期）；
    - categories：快照的种类，默认取授权此刻的 categories；
    - company_pdf：给了就同时登记公司版 PDF（AI_REPORT_COMPANY，写进版本的 company_asset_id）；
    - PDF 写进应用的私有存储目录（文件名 = 文件编号）。返回 SeededReport（即 report_id）。"""
    from huahai_iot_farm.ai_report_periods import month_period

    if insured is not None:
        with platform() as c:
            _act_as(c, ins.admin, ins.admin_session)
            set_insured_in(c, grant_id, *insured)
            leave_admin(c)
    with _owner() as c:
        insured_from, insured_until, granted = c.execute(
            "SELECT insured_from,insured_until,categories FROM farm.insurer_grants WHERE grant_id=%s",
            (grant_id,),
        ).fetchone()
        period = month_period(insured_from, insured_until, index) if kind == "MONTH" else None
        start, end = (period.start, period.end) if period else (insured_from, insured_until)
        tail = uuid4().hex[:6].upper()
        letter = kind[0]
        report = str(c.execute(
            "INSERT INTO farm.ai_reports(grant_id,insurer_id,organization_id,station_id,insured_from,"
            "period_kind,period_index,period_start,period_end,insurer_no,company_no,latest_version,state) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'READY') RETURNING report_id",
            (grant_id, ins.insurer["insurer_id"], ins.org, station or ins.station, insured_from, kind, index,
             start, end, f"AIR-{letter}{index:02d}-{insured_from:%Y%m%d}-{tail}",
             f"AIC-{letter}{index:02d}-{insured_from:%Y%m%d}-{tail}", version),
        ).fetchone()[0])
        sha = hashlib.sha256(pdf).hexdigest()
        asset = str(c.execute(
            "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,object_key,sha256,"
            "content_type,byte_size,upload_state,upload_purpose) VALUES(%s,%s,gen_random_uuid(),"
            "gen_random_uuid()::text,%s,'application/pdf',%s,'VERIFIED','AI_REPORT_INSURER') "
            "RETURNING asset_id",
            (ins.org, ins.s.ids.people["超管"], sha, len(pdf)),
        ).fetchone()[0])
        company = None
        if company_pdf is not None:
            company = str(c.execute(
                "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,object_key,sha256,"
                "content_type,byte_size,upload_state,upload_purpose) VALUES(%s,%s,gen_random_uuid(),"
                "gen_random_uuid()::text,%s,'application/pdf',%s,'VERIFIED','AI_REPORT_COMPANY') "
                "RETURNING asset_id",
                (ins.org, ins.s.ids.people["超管"], hashlib.sha256(company_pdf).hexdigest(),
                 len(company_pdf)),
            ).fetchone()[0])
        payload = {"schema": "ai-report-facts-v1",
                   "categories": list(categories) if categories is not None
                   else [x for x in granted if x != "PROFILE"]}
        c.execute(
            "INSERT INTO farm.ai_report_versions(report_id,version,content_sha256,payload,unit_ids,"
            "insurer_asset_id,insurer_pdf_sha256,company_asset_id,company_pdf_sha256,data_cutoff_at) "
            "VALUES(%s,%s,%s,%s::jsonb,%s::uuid[],%s,%s,%s,%s,now())",
            (report, version, hashlib.sha256(report.encode()).hexdigest(), json.dumps(payload),
             [str(u) for u in units], asset, sha, company,
             hashlib.sha256(company_pdf).hexdigest() if company_pdf is not None else None),
        )
    root = ins.app.state.farm_service.private_storage_root
    (root / asset).write_bytes(pdf)
    if company is not None:
        (root / company).write_bytes(company_pdf)
    seeded = SeededReport(report)
    seeded.insurer_asset, seeded.company_asset = asset, company
    return seeded


def regrant(ins, grant_id, units, categories):  # noqa: F811
    """改一条授权的塘口范围和种类（mode=UNITS；有效期、备注不变），经 070 的 admin_rpc.insurer_grant_save。"""
    with _owner() as c:
        version, valid_from, valid_until, note = c.execute(
            "SELECT version,(valid_from AT TIME ZONE 'Asia/Shanghai')::date,"
            "(valid_until AT TIME ZONE 'Asia/Shanghai')::date - 1,note "
            "FROM farm.insurer_grants WHERE grant_id=%s",
            (grant_id,),
        ).fetchone()
    body = {
        "organization_id": ins.org,
        "scope": {"mode": "UNITS", "unit_ids": [str(u) for u in units], "station_ids": []},
        "categories": list(categories),
        "valid_from": valid_from.isoformat(),
        "valid_until": valid_until.isoformat(),
        "note": note,
    }
    with platform() as c:
        _act_as(c, ins.admin, ins.admin_session)
        _save_grant(c, ins.insurer["insurer_id"], body, grant_id, version)
        leave_admin(c)


def _list(client):
    got = client.get(f"{INS}/ai-reports")
    assert got.status_code == 200, got.text
    return got.json()["data"]


def _access(client, report):
    return client.post(f"{INS}/ai-reports/{report}/access")


def test_list_download_and_every_way_of_losing_access(ins):  # noqa: F811
    g = grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE", "DOCUMENTS", "READINGS"])
    report = seed_ready_report(ins, g, units=[ins.pond_a, ins.pond_b], pdf=b"%PDF-1.4 demo", insured=PAST)
    body = _list(ins.client)
    assert len(body["items"]) == 1
    group = body["items"][0]
    assert group["station_id"] == str(ins.station) and group["station_name"] and group["organization_name"]
    assert group["QUARTER"] == [] and group["YEAR"] == [] and group["upcoming"] is None  # 保险期已全部结束
    item = group["MONTH"][0]
    assert item["title"] == "承保基地月度AI分析报告" and item["report_no"].startswith("AIR-M01-")
    assert item["report_id"] == report and item["version"] == 1 and item["generated_at"]
    assert item["period_label"] == f"{PAST[0]} 至 {PAST[1]}（保险期第 1 个月）"
    access = _access(ins.client, report).json()["data"]
    assert access["url"].endswith(f"/insurer/ai-reports/{report}/download")
    assert set(access["headers"]) == {"X-Farm-Media-Grant"} and access["expires_at"]
    got = ins.client.get(access["url"], headers=access["headers"])
    assert got.status_code == 200 and got.content.startswith(b"%PDF")
    assert got.headers["cache-control"] == "private, no-store"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["content-type"].startswith("application/pdf")
    regrant(ins, g, [ins.pond_a], ["PROFILE", "DOCUMENTS", "READINGS"])  # 去掉一口塘
    assert _list(ins.client)["items"] == []
    assert ins.client.get(access["url"], headers=access["headers"]).status_code == 404  # 旧凭据也不行
    assert _access(ins.client, report).status_code == 404


def test_other_insurer_and_expired_grant_get_404(ins):  # noqa: F811
    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    report = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 demo")
    other = second_insurer_client(ins)
    assert other.post(f"{INS}/ai-reports/{report}/access").status_code == 404
    assert other.get(f"{INS}/ai-reports").json()["data"]["items"] == []
    issued = _access(ins.client, report).json()["data"]
    assert ins.client.get(issued["url"], headers=issued["headers"]).status_code == 200
    revoke(ins, g)
    assert _access(ins.client, report).status_code == 404
    assert _list(ins.client)["items"] == []
    # 收回之前换到的凭据，之后下载也是 404
    assert ins.client.get(issued["url"], headers=issued["headers"]).status_code == 404


def test_upcoming_period_is_shown(ins):  # noqa: F811
    today = date.today()
    insured = (today - timedelta(days=10), today + timedelta(days=365))
    grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"], insured=insured)
    item = _list(ins.client)["items"][0]
    assert item["MONTH"] == [] and item["upcoming"]["index"] == 1
    assert item["upcoming"]["kind"] == "MONTH"
    assert item["upcoming"]["period_start"] == (today - timedelta(days=10)).isoformat()
    assert item["upcoming"]["available_on"] == (date.fromisoformat(item["upcoming"]["period_end"])
                                                + timedelta(days=1)).isoformat()


def test_report_hidden_when_a_section_category_is_closed(ins):  # noqa: F811
    """快照里的种类（READINGS）被关掉：整份报告不可见；没开 DOCUMENTS：连基地都不列。"""
    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS", "READINGS"])
    report = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 demo", insured=PAST)
    assert [r["report_id"] for r in _list(ins.client)["items"][0]["MONTH"]] == [report]
    # 关掉种类之前换到的凭据，之后下载也是 404
    issued = _access(ins.client, report).json()["data"]
    regrant(ins, g, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    assert _list(ins.client)["items"] == []
    assert _access(ins.client, report).status_code == 404
    assert ins.client.get(issued["url"], headers=issued["headers"]).status_code == 404
    regrant(ins, g, [ins.pond_a], ["PROFILE", "READINGS"])
    assert _list(ins.client)["items"] == []


def test_grant_token_checks(ins, monkeypatch):  # noqa: F811
    """凭据：别的报告路径、篡改、照片凭据、过期（410）一律拿不到；别人的会话拿去也不行。"""
    from huahai_iot_farm import insurer_ai_reports

    g = grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE", "DOCUMENTS"])
    first = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 one")
    second = seed_ready_report(ins, g, units=[ins.pond_b], pdf=b"%PDF-1.4 two", index=1, kind="QUARTER")
    group = _list(ins.client)["items"][0]
    assert [r["report_id"] for r in group["MONTH"]] == [first]
    assert [r["report_id"] for r in group["QUARTER"]] == [second]
    assert group["QUARTER"][0]["title"] == "承保基地季度AI分析报告"
    access = _access(ins.client, first).json()["data"]
    token = access["headers"]["X-Farm-Media-Grant"]
    # 拿 first 的凭据下 second
    assert ins.client.get(f"{INS}/ai-reports/{second}/download", headers=access["headers"]).status_code == 404
    # 没凭据 / 篡改
    assert ins.client.get(access["url"]).status_code == 404
    bad = token[:-1] + ("0" if token[-1] != "0" else "1")
    assert ins.client.get(access["url"], headers={"X-Farm-Media-Grant": bad}).status_code == 404
    # 别家保险公司的人拿去用
    other = second_insurer_client(ins)
    assert other.get(access["url"], headers=access["headers"]).status_code == 404
    # 照片 / 资料的凭据（kind=INSURER）与报告凭据互不通用
    asset, _ = _photo(ins, ins.pond_a, "green")
    photo_grant = grant(ins, [ins.pond_a], ["PROFILE", "PHOTOS"])
    photo = ins.client.post(f"{INS}/units/{ins.pond_a}/media/{asset}/access").json()["data"]
    assert ins.client.get(photo["url"], headers=photo["headers"]).status_code == 200
    assert ins.client.get(access["url"], headers=photo["headers"]).status_code == 404
    assert ins.client.get(photo["url"], headers=access["headers"]).status_code == 404
    revoke(ins, photo_grant)
    # 过期
    later = insurer_ai_reports._now() + insurer_ai_reports.GRANT_SECONDS + 1
    monkeypatch.setattr(insurer_ai_reports, "_now", lambda: later)
    assert ins.client.get(access["url"], headers=access["headers"]).status_code == 410


def test_preview_sees_exactly_what_the_insurer_sees_and_display_gets_404(ins, tmp_path):  # noqa: F811
    """平台预览（as_insurer）经 096 的预览函数：列表、凭据、下载与这家保险公司的人一致；
    预览凭据记着 as_insurer，只能由换它的平台超管会话下载。大屏幕账号一律 404。"""
    from test_insurer_display_postgres import _computers as display_computers
    from test_insurer_preview_postgres import _computers as preview_computers

    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    report = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 demo")
    pcs = preview_computers(ins, tmp_path)
    me = f"as_insurer={ins.insurer['insurer_id']}"
    platform_pc = pcs["platform"]
    theirs = _list(ins.client)
    assert theirs["items"][0]["upcoming"] is not None  # 默认保险期第 1 期还没到期
    assert _list_at(platform_pc, f"?{me}") == theirs
    issued = platform_pc.post(f"{INS}/ai-reports/{report}/access?{me}").json()["data"]
    assert issued["url"].endswith(f"/insurer/ai-reports/{report}/download")
    claims = json.loads(bytes.fromhex(issued["headers"]["X-Farm-Media-Grant"].split(".")[0]))
    assert claims["as_insurer"] == ins.insurer["insurer_id"] and claims["kind"] == "INSURER_AI_REPORT"
    got = platform_pc.get(issued["url"], headers=issued["headers"])
    assert got.status_code == 200 and got.content == b"%PDF-1.4 demo"
    assert got.headers["cache-control"] == "private, no-store"
    # 预览凭据：保险人员本人（小程序 / 电脑）拿去用都不行
    assert ins.client.get(issued["url"], headers=issued["headers"]).status_code == 404
    assert pcs["insurer"].get(issued["url"], headers=issued["headers"]).status_code == 404
    # 预览不存在的保险公司：404
    nobody = f"as_insurer={uuid4()}"
    assert platform_pc.get(f"{INS}/ai-reports?{nobody}").status_code == 404
    assert platform_pc.post(f"{INS}/ai-reports/{report}/access?{nobody}").status_code == 404
    # 非平台超管带 as_insurer 一律 404
    assert pcs["farm"].get(f"{INS}/ai-reports?{me}").status_code == 404
    assert pcs["insurer"].post(f"{INS}/ai-reports/{report}/access?{me}").status_code == 404
    # 保险人员本人的电脑会话照常能看、能下；小程序会话拿电脑会话的凭据不行
    assert _list(pcs["insurer"]) == theirs
    own = pcs["insurer"].post(f"{INS}/ai-reports/{report}/access").json()["data"]
    assert pcs["insurer"].get(own["url"], headers=own["headers"]).status_code == 200
    assert ins.client.get(own["url"], headers=own["headers"]).status_code == 404
    # 收回之后预览也看不到、预览凭据也下不了
    revoke(ins, g)
    assert _list_at(platform_pc, f"?{me}")["items"] == []
    assert platform_pc.get(issued["url"], headers=issued["headers"]).status_code == 404
    assert platform_pc.post(f"{INS}/ai-reports/{report}/access?{me}").status_code == 404
    screen = display_computers(ins, tmp_path)["display"]
    assert screen.get(f"{INS}/ai-reports").status_code == 404
    assert screen.post(f"{INS}/ai-reports/{report}/access").status_code == 404


def _list_at(client, query):
    got = client.get(f"{INS}/ai-reports{query}")
    assert got.status_code == 200, got.text
    return got.json()["data"]
