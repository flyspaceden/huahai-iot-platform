"""承保基地 AI 分析报告第 1 期 Task 14：养殖公司查看公司版报告（GET /organizations/{id}/ai-reports），
以及通用文件接口（POST …/media/{asset_id}/access-url、GET …/download）对两种报告文件的把关。
“同一基地只露一串”、只给公司版、没有保险字段全部由 096 的库函数判；这里验接口层：开通开关、
按基地查看范围过滤、can_download、保险公司版和没被选中的那串永远拿不到。
AI 收费第二期 Task 10（迁移 116）：开关关着、收费总开关 OBSERVE / ENFORCE 时，
报告涉及的塘和地块里至少一个已开通也能看（116 的 *_for_units 函数）；
METER_ONLY、收费服务连不上时同第一期；以及 116 的回退。
前提：本地专用测试库（已执行 070–077、094、096、116；不需要 095）。
报告用 Task 13 的 seed_ready_report 直接插。"""

import json
from unittest.mock import ANY

import pytest
from insurer_scene import _cmd, as_platform, grant, ins, scene, second_insurer_client  # noqa: F401
from people_scene import PREFIX, new_phone, owner
from test_insurer_ai_reports_postgres import seed_ready_report


def enable_company(ins, org, enabled=True):  # noqa: F811
    """平台开 / 关这家公司的公司版报告（094 的 admin_rpc.company_ai_report_access_set，带当前版本）。"""
    with owner() as c:
        row = c.execute(
            "SELECT version FROM farm.company_ai_report_access WHERE organization_id=%s", (org,)
        ).fetchone()
    as_platform(
        ins, "SELECT admin_rpc.company_ai_report_access_set(%s,%s,%s,%s,%s::jsonb)",
        (org, enabled, row["version"] if row else 0, "测试开通" if enabled else "测试关闭", _cmd()),
    )


def member_client(ins, *, station, permissions=(), role="FARMER"):  # noqa: F811
    """新加一位只管某个基地（东平 / 西平）的成员；permissions 里的码写成个人调整
    （reports.read 是按基地派生的共享阅读码，写不写都一样）。"""
    station_id = {"东平": ins.s.ids.east, "西平": ins.s.ids.west}[station]
    name = f"{station}成员{len(ins.s.ids.people)}"
    ins.s.person(name, role, phone=new_phone(), scopes=[("station", station_id)])
    with owner() as c:
        for code in permissions:
            c.execute(
                "INSERT INTO farm.member_permission_overrides"
                "(organization_id,membership_id,permission_code,allowed,updated_by) VALUES(%s,%s,%s,true,%s)",
                (ins.org, ins.s.ids.members[name], code, ins.s.ids.people[name]),
            )
    return ins.s.client(name)


def access_url(client, org, asset, purpose="VIEW"):
    return client.post(f"{PREFIX}/organizations/{org}/media/{asset}/access-url", json={"purpose": purpose})


def download(client, org, asset, purpose="VIEW"):
    got = access_url(client, org, asset, purpose)
    assert got.status_code == 200, got.text
    issued = got.json()["data"]
    return client.get(issued["url"], headers=issued["headers"])


def _list(client, org):
    got = client.get(f"{PREFIX}/organizations/{org}/ai-reports")
    assert got.status_code == 200, got.text
    return got.json()["data"]


def test_company_sees_nothing_until_enabled_then_only_the_company_version(ins):  # noqa: F811
    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    r = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 i", company_pdf=b"%PDF-1.4 c")
    assert _list(ins.farm, ins.org) == {"enabled": False, "can_download": ANY, "items": []}
    assert access_url(ins.farm, ins.org, r.company_asset).status_code == 404
    enable_company(ins, ins.org)
    data = _list(ins.farm, ins.org)
    assert data["enabled"] is True and data["can_download"] is True  # 公司负责人
    [item] = data["items"]
    assert set(item) == {"report_id", "station_id", "station_name", "title", "period_label", "report_no",
                         "version", "generated_at", "asset_id"}
    assert item["report_no"].startswith("AIC-") and item["asset_id"] == str(r.company_asset)
    assert item["report_id"] == r and item["station_id"] == str(ins.station)
    assert item["station_name"] == "东平基地"
    assert item["title"] == "承保基地月度AI分析报告" and item["version"] == 1 and item["generated_at"]
    assert item["period_label"].endswith("（保险期第 1 个月）")
    text = json.dumps(data, ensure_ascii=False)
    assert "AIR-" not in text and "insurer" not in text and "grant" not in text
    assert ins.insurer["name"] not in text and str(r.insurer_asset) not in text
    assert access_url(ins.farm, ins.org, r.company_asset).status_code == 200
    got = download(ins.farm, ins.org, r.company_asset, "DOWNLOAD")
    assert got.status_code == 200 and got.content == b"%PDF-1.4 c"
    assert got.headers["cache-control"] == "private, no-store"
    assert access_url(ins.farm, ins.org, r.insurer_asset).status_code == 404  # 保险公司版永远拿不到
    assert access_url(ins.farm, ins.org, r.insurer_asset, "DOWNLOAD").status_code == 404
    # 关掉开关：列表空、文件 404；以前换到的凭据下载也 404
    issued = access_url(ins.farm, ins.org, r.company_asset).json()["data"]
    enable_company(ins, ins.org, False)
    assert _list(ins.farm, ins.org)["items"] == [] and _list(ins.farm, ins.org)["enabled"] is False
    assert access_url(ins.farm, ins.org, r.company_asset).status_code == 404
    assert ins.farm.get(issued["url"], headers=issued["headers"]).status_code == 404
    enable_company(ins, ins.org)  # 重新开通后恢复
    assert [i["report_id"] for i in _list(ins.farm, ins.org)["items"]] == [r]


def test_member_without_station_scope_or_permission_gets_nothing(ins):  # noqa: F811
    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    enable_company(ins, ins.org)
    r = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 i", company_pdf=b"%PDF-1.4 c")
    west = member_client(ins, station="西平", permissions=["reports.read"])  # 看不到东平
    assert _list(west, ins.org)["items"] == []
    assert access_url(west, ins.org, r.company_asset).status_code in (403, 404)
    # 东平的人：能看列表和打开，没有“下载报告”时 can_download=false、下载用途 403
    east = member_client(ins, station="东平")
    data = _list(east, ins.org)
    assert data["can_download"] is False and [i["asset_id"] for i in data["items"]] == [str(r.company_asset)]
    assert download(east, ins.org, r.company_asset).status_code == 200
    assert access_url(east, ins.org, r.company_asset, "DOWNLOAD").status_code == 403
    assert access_url(east, ins.org, r.insurer_asset).status_code == 404
    loader = member_client(ins, station="东平", permissions=["reports.download"])
    assert _list(loader, ins.org)["can_download"] is True
    assert download(loader, ins.org, r.company_asset, "DOWNLOAD").content == b"%PDF-1.4 c"


def test_only_one_series_per_base_and_the_duplicate_file_is_unreachable(ins):  # noqa: F811
    """同一基地两家保险公司各出一份重叠的报告：公司只看到先来的那份，后一份的公司版文件 404。"""
    enable_company(ins, ins.org)
    first = seed_ready_report(ins, grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"]), units=[ins.pond_a],
                              pdf=b"%PDF-1.4 i1", company_pdf=b"%PDF-1.4 c1")
    second = seed_ready_report(ins, grant(ins, [ins.pond_b], ["PROFILE", "DOCUMENTS"]), units=[ins.pond_b],
                               pdf=b"%PDF-1.4 i2", company_pdf=b"%PDF-1.4 c2")
    items = _list(ins.farm, ins.org)["items"]
    assert [i["report_id"] for i in items] == [first]
    assert str(second.company_asset) not in json.dumps(items)
    assert download(ins.farm, ins.org, first.company_asset).content == b"%PDF-1.4 c1"
    for asset in (second.company_asset, second.insurer_asset, first.insurer_asset):
        assert access_url(ins.farm, ins.org, asset).status_code == 404
        assert access_url(ins.farm, ins.org, asset, "DOWNLOAD").status_code == 404


def test_other_company_asset_and_record_attachment_are_refused(ins):  # noqa: F811
    """别家公司的报告文件 404；报告文件不能挂到生产记录上（免得经记录附件露出文件编号）。"""
    from huahai_iot_farm import production

    enable_company(ins, ins.org)
    r = seed_ready_report(ins, grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"]), units=[ins.pond_a],
                          pdf=b"%PDF-1.4 i", company_pdf=b"%PDF-1.4 c")
    # 别家公司的报告文件：本公司的人拿它的编号查，库里按本公司查不到 → 404（含公司负责人）
    with owner() as c:
        other_org = c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(gen_random_uuid(),%s) "
            "RETURNING organization_id", ("别家养殖" + str(r)[:6],),
        ).fetchone()["organization_id"]
        foreign = [
            c.execute(
                "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,object_key,sha256,"
                "content_type,byte_size,upload_state,upload_purpose) VALUES(%s,%s,gen_random_uuid(),"
                "gen_random_uuid()::text,%s,'application/pdf',10,'VERIFIED',%s) RETURNING asset_id",
                (other_org, ins.s.ids.people["超管"], "0" * 64, purpose),
            ).fetchone()["asset_id"]
            for purpose in ("AI_REPORT_COMPANY", "AI_REPORT_INSURER")
        ]
    for asset in foreign:
        assert access_url(ins.farm, ins.org, asset).status_code == 404

    def attach(tx):
        for asset in (r.company_asset, r.insurer_asset):
            with pytest.raises(Exception) as caught:
                production.assert_asset(tx, asset)
            assert caught.value.status == 409
        return True

    assert ins.repository().run(ins.s.ids.people["超管"], ins.org, attach)


def test_insurer_stand_in_gets_404(ins):  # noqa: F811
    """保险查看替身（INSURER_VIEWER）走公司报告列表和文件判定一律 404；保险人员本人进不了公司路由。"""
    from huahai_iot_farm import ai_report_company_api, media
    from huahai_iot_farm.insurer_access import CATEGORY_PERMISSIONS, InsurerView
    from huahai_iot_farm.repository import FarmError

    enable_company(ins, ins.org)
    g = grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"])
    r = seed_ready_report(ins, g, units=[ins.pond_a], pdf=b"%PDF-1.4 i", company_pdf=b"%PDF-1.4 c")
    codes = CATEGORY_PERMISSIONS["PROFILE"] | CATEGORY_PERMISSIONS["DOCUMENTS"] | {"reports.read",
                                                                                  "reports.download"}
    for op in (
        ai_report_company_api.list_reports,
        lambda tx: media.asset_access(tx, r.company_asset),
        lambda tx: media.asset_access(tx, r.insurer_asset),
    ):
        with pytest.raises(FarmError) as caught:
            ins.repository().run(
                ins.person, ins.org, op,
                insurer_view=InsurerView(ins.insurer["insurer_id"], (ins.pond_a,), frozenset(codes)),
                read_only=True,
            )
        assert caught.value.status == 404
    assert ins.client.get(f"{PREFIX}/organizations/{ins.org}/ai-reports").status_code in (403, 404)
    other = second_insurer_client(ins)
    assert other.get(f"{PREFIX}/organizations/{ins.org}/ai-reports").status_code in (403, 404)


class _QuotaGate:
    """只回 quota 的收费服务替身：entitled = 已开通对象编号；entitled=None = 收费服务连不上。"""

    configured = True

    def __init__(self, entitled, mode="ENFORCE"):
        self.entitled, self.mode = entitled, mode

    def quota(self, tenant_id):
        return None if self.entitled is None else {"mode": self.mode, "entitled_object_ids": self.entitled}


def _with_gate(ins, gate):  # noqa: F811
    service = ins.app.state.farm_service
    before = service.ai_gate
    service.ai_gate = gate
    return service, before


def test_switch_off_but_an_involved_pond_entitled_shows_the_report(ins):  # noqa: F811
    """开关关着、报告涉及的塘里有一口已开通、总开关 ENFORCE / OBSERVE → 能看、能取文件。"""
    r = seed_ready_report(ins, grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"]), units=[ins.pond_a],
                          pdf=b"%PDF-1.4 i", company_pdf=b"%PDF-1.4 c")
    service, before = _with_gate(ins, _QuotaGate(["not-a-uuid", str(ins.pond_a)]))
    try:
        data = _list(ins.farm, ins.org)
        assert data["enabled"] is True and [i["report_id"] for i in data["items"]] == [r]
        assert download(ins.farm, ins.org, r.company_asset, "DOWNLOAD").content == b"%PDF-1.4 c"
        assert access_url(ins.farm, ins.org, r.insurer_asset).status_code == 404  # 保险公司版照旧拿不到
        service.ai_gate = _QuotaGate([str(ins.pond_a)], mode="OBSERVE")
        assert [i["report_id"] for i in _list(ins.farm, ins.org)["items"]] == [r]
    finally:
        service.ai_gate = before


def test_switch_off_and_nothing_entitled_shows_nothing(ins):  # noqa: F811
    """开关关着时以下都和第一期一样看不到：开通的塘不在报告范围里、一个也没开通、
    总开关 METER_ONLY（即使涉及的塘已开通）、收费服务连不上。"""
    r = seed_ready_report(ins, grant(ins, [ins.pond_a], ["PROFILE", "DOCUMENTS"]), units=[ins.pond_a],
                          pdf=b"%PDF-1.4 i", company_pdf=b"%PDF-1.4 c")
    service, before = _with_gate(ins, None)
    try:
        for gate in (_QuotaGate([str(ins.pond_b)]), _QuotaGate([]),
                     _QuotaGate([str(ins.pond_a)], mode="METER_ONLY"), _QuotaGate(None)):
            service.ai_gate = gate
            assert _list(ins.farm, ins.org) == {"enabled": False, "can_download": ANY, "items": []}
            assert access_url(ins.farm, ins.org, r.company_asset).status_code == 404
    finally:
        service.ai_gate = before


def test_116_rollback_round_trip():
    """116 回退两遍都干净（只删自己的三个函数），再执行恢复；内部函数不授给运行账号。整段回滚。"""
    from pathlib import Path

    next_dir = Path(__file__).resolve().parents[2] / "sql/baseline/next"
    up, down = (next_dir / "116_ai_report_unit_access.sql",
                next_dir / "rollback/116_ai_report_unit_access_down.sql")

    def strip(path):
        lines = path.read_text().splitlines()
        return "\n".join(line for line in lines if line.strip() not in {"BEGIN;", "COMMIT;"})

    funcs = ("farm.company_ai_reports_for_units(uuid[])",
             "farm.company_ai_report_asset_station_for_units(uuid,uuid[])",
             "farm.company_ai_report_picked_any()")

    def present(c):
        sql = "SELECT to_regprocedure(%s) IS NOT NULL AS ok"
        return [c.execute(sql, (f,)).fetchone()["ok"] for f in funcs]

    with owner() as c, c.transaction(force_rollback=True):
        c.execute(strip(up))
        assert present(c) == [True, True, True]
        granted = [c.execute("SELECT has_function_privilege('huahai_farm_runtime',%s,'EXECUTE') AS ok",
                             (f,)).fetchone()["ok"] for f in funcs]
        assert granted == [True, True, False]
        public = [c.execute("SELECT has_function_privilege('public',%s,'EXECUTE') AS ok",
                            (f,)).fetchone()["ok"] for f in funcs[:2]]
        assert public == [False, False]
        for _ in range(2):
            c.execute(strip(down))
        assert present(c) == [False, False, False]
        kept = "SELECT to_regprocedure('farm.company_ai_reports()') IS NOT NULL AS ok"
        assert c.execute(kept).fetchone()["ok"]  # 096 的函数不动
        c.execute(strip(up))
        assert present(c) == [True, True, True]
