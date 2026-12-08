"""锦鲤月度养殖报告 Task 7：列表接口 GET /organizations/{id}/koi/monthly-reports，
以及通用文件接口（POST …/media/{asset_id}/access-url、GET …/download）对月报文件的把关。

谁能看：公司超级管理员，或场长 / 公司管理员且范围是全公司；能下载另要“下载报告”。其余一律 404
（养殖员、只看、只管部分基地的场长、只看大屏、保险查看替身、非锦鲤公司）。只认 READY 报告当前的文件。
报告行和文件用属主账号直接插；为不和同库其它用例（同公司 2026 年的月份）撞 UNIQUE，用 1999 年的月份，
只清自己插的行和文件。"""

from uuid import uuid4

import pytest
from koi_fixtures import koi_clients, koi_company, member_client, owner, set_business_type  # noqa: F401
from test_farm_postgres import ORG_PATH, I, clients, database  # noqa: F401

from huahai_iot_farm import koi_monthly_api, media, production
from huahai_iot_farm.insurer_access import InsurerView
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import FarmError, PostgresFarmRepository

URL = ORG_PATH + "/koi/monthly-reports"
PDF = b"%PDF-1.4 koi monthly"


def _asset(tmp_path, content=PDF):
    with owner() as c:
        asset = c.execute(
            "INSERT INTO farm.media_assets(organization_id,uploaded_by,client_asset_id,sha256,content_type,"
            "byte_size,upload_state,upload_purpose) VALUES(%s,%s,%s,%s,'application/pdf',%s,'VERIFIED',"
            "'KOI_MONTHLY_REPORT') RETURNING asset_id",
            (I["organization_id"], LOCAL_PROFILES["admin"], uuid4(), "0" * 64, len(content)),
        ).fetchone()[0]
    (tmp_path / str(asset)).write_bytes(content)
    return str(asset)


@pytest.fixture
def report(tmp_path, koi_company):  # noqa: F811
    """1999-11 一份 READY 报告（带文件），1999-10 一份生成中（RUNNING，带租约）。"""
    made = {"reports": [], "assets": []}
    asset = _asset(tmp_path)
    made["assets"].append(asset)
    with owner() as c:
        for month in ("1999-11-01", "1999-10-01"):
            c.execute(
                "DELETE FROM farm.koi_monthly_reports WHERE organization_id=%s AND month=%s",
                (I["organization_id"], month),
            )
        made["reports"].append(c.execute(
            "INSERT INTO farm.koi_monthly_reports(organization_id,month,state,asset_id,pdf_sha256,payload,"
            "closing_keeping,generated_at) VALUES(%s,'1999-11-01','READY',%s,%s,'{}',3,clock_timestamp()) "
            "RETURNING report_id",
            (I["organization_id"], asset, "0" * 64),
        ).fetchone()[0])
        made["reports"].append(c.execute(
            "INSERT INTO farm.koi_monthly_reports(organization_id,month,state,lease_token,lease_until) "
            "VALUES(%s,'1999-10-01','RUNNING',gen_random_uuid(),clock_timestamp()+interval '15 minutes') "
            "RETURNING report_id",
            (I["organization_id"],),
        ).fetchone()[0])
    try:
        yield {"asset": asset, "ready": made["reports"][0], "made": made}
    finally:
        with owner() as c:
            c.execute("DELETE FROM farm.koi_monthly_reports WHERE report_id=ANY(%s)", (made["reports"],))
            c.execute("DELETE FROM farm.media_assets WHERE asset_id=ANY(%s::uuid[])", (made["assets"],))


def _mine(body):
    return [item for item in body["items"] if item["month"].startswith("1999-")]


def _access(client, asset, purpose="VIEW"):
    return client.post(f"{ORG_PATH}/media/{asset}/access-url", json={"purpose": purpose})


def _downloader(database, tmp_path):  # noqa: F811
    """全公司场长，个人调整加了“下载报告”。"""
    name = "锦鲤月报下载场长" + uuid4().hex[:6]
    client = member_client(database, tmp_path, "MANAGER", name=name)
    with owner() as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides"
            "(organization_id,membership_id,permission_code,allowed,updated_by) "
            "SELECT m.organization_id,m.membership_id,'reports.download',true,m.user_id "
            "FROM farm.company_memberships m JOIN farm.business_users u USING(user_id) "
            "WHERE m.organization_id=%s AND u.display_name=%s",
            (I["organization_id"], name),
        )
    return client


def test_company_wide_manager_can_list(koi_clients, report):  # noqa: F811
    got = koi_clients.admin.get(URL)
    assert got.status_code == 200, got.text
    body = got.json()["data"]
    assert isinstance(body["can_download"], bool)
    [ready, stale] = _mine(body)
    assert set(ready) == {"month", "state", "asset_id", "generated_at"}
    assert ready["month"] == "1999-11" and ready["state"] == "READY" and ready["asset_id"] == report["asset"]
    assert ready["generated_at"]
    # 1999-10 早已过了生成期，库里还是 RUNNING 也对外报 FAILED，不给文件
    assert stale["month"] == "1999-10" and stale["state"] == "FAILED" and stale["asset_id"] is None
    months = [item["month"] for item in body["items"]]
    assert months == sorted(months, reverse=True) and len(months) <= 36


def test_others_get_404(database, tmp_path, koi_clients, report):  # noqa: F811
    scoped_manager = member_client(
        database, tmp_path, "MANAGER", name="锦鲤部分基地场长", scope_mode="SCOPED"
    )
    screen_viewer = member_client(database, tmp_path, "SCREEN_VIEWER", name="锦鲤只看大屏")
    others = (koi_clients.farmer, koi_clients.reviewer, koi_clients.viewer, scoped_manager, screen_viewer)
    for client in others:
        got = client.get(URL)
        assert got.status_code == 404, got.text
    # 保险查看替身（带着报告码也不行）：列表和文件判定都 404
    view = InsurerView(str(uuid4()), (), frozenset({"reports.read", "reports.download"}))
    for op in (koi_monthly_api.list_reports, lambda tx: media.asset_access(tx, report["asset"])):
        with pytest.raises(FarmError) as caught:
            PostgresFarmRepository(database).run(
                LOCAL_PROFILES["admin"], I["organization_id"], op, insurer_view=view, read_only=True
            )
        assert caught.value.status == 404
    # 改回水产养殖公司：场长也 404，文件也 404
    set_business_type("AQUACULTURE")
    assert koi_clients.admin.get(URL).status_code == 404
    assert _access(koi_clients.admin, report["asset"]).status_code == 404


def test_file_access_follows_same_rule(database, tmp_path, koi_clients, report):  # noqa: F811
    admin, asset = koi_clients.admin, report["asset"]
    can = admin.get(URL).json()["data"]["can_download"]
    issued = _access(admin, asset)
    assert issued.status_code == 200, issued.text
    lease = issued.json()["data"]
    got = admin.get(lease["url"], headers=lease["headers"])
    assert got.status_code == 200 and got.content == PDF
    assert _access(admin, asset, "DOWNLOAD").status_code == (200 if can else 403)
    assert _access(admin, asset, "BOGUS").status_code == 422
    # 有“下载报告”的全公司场长：能下载
    loader = _downloader(database, tmp_path)
    assert loader.get(URL).json()["data"]["can_download"] is True
    lease = _access(loader, asset, "DOWNLOAD").json()["data"]
    assert loader.get(lease["url"], headers=lease["headers"]).content == PDF
    scoped_manager = member_client(
        database, tmp_path, "MANAGER", name="锦鲤部分基地场长", scope_mode="SCOPED"
    )
    for client in (koi_clients.farmer, koi_clients.reviewer, koi_clients.viewer, scoped_manager):
        assert _access(client, asset).status_code == 404
        assert _access(client, asset, "DOWNLOAD").status_code == 404
    # 报告换了文件：旧文件 404，新文件可看；不是 READY 报告当前文件的月报文件也 404
    newer = _asset(tmp_path, b"%PDF-1.4 newer")
    report["made"]["assets"].append(newer)
    with owner() as c:
        c.execute(
            "UPDATE farm.koi_monthly_reports SET asset_id=%s WHERE report_id=%s", (newer, report["ready"])
        )
    assert _access(admin, asset).status_code == 404
    assert _access(admin, newer).status_code == 200
    with owner() as c:
        c.execute(
            "UPDATE farm.koi_monthly_reports SET state='QUEUED',asset_id=NULL WHERE report_id=%s",
            (report["ready"],),
        )
    assert _access(admin, newer).status_code == 404


def _company_owner(database, tmp_path):  # noqa: F811
    """公司超级管理员（有效任命）；范围只给部分基地，证明靠的是超管身份而不是“全公司场长”那条。
    返回 (client, cleanup)，cleanup 撤掉任命、让成员离职，不在共用库留下超管。"""
    name = "锦鲤月报超管" + uuid4().hex[:6]
    client = member_client(database, tmp_path, "COMPANY_ADMIN", name=name, scope_mode="SCOPED")
    with owner() as c:
        user, member = c.execute(
            "SELECT m.user_id,m.membership_id FROM farm.company_memberships m JOIN farm.business_users u "
            "USING(user_id) WHERE m.organization_id=%s AND u.display_name=%s",
            (I["organization_id"], name),
        ).fetchone()
        c.execute(
            "INSERT INTO farm.company_permission_owners(organization_id,user_id,membership_id,state,version,"
            "appointed_by) VALUES(%s,%s,%s,'ACTIVE',1,%s)",
            (I["organization_id"], user, member, user),
        )
        # 超管认定要求本人绑定过微信（farm.business_user_is_company_permission_owner）
        c.execute(
            "INSERT INTO farm.wechat_identities(user_id,appid,openid) VALUES(%s,'wx-koi-monthly-test',%s)",
            (user, "openid-" + uuid4().hex),
        )

    def cleanup():
        with owner() as c:
            c.execute("DELETE FROM farm.company_permission_owners WHERE membership_id=%s", (member,))
            c.execute("DELETE FROM farm.wechat_identities WHERE user_id=%s", (user,))
            c.execute("UPDATE farm.company_memberships SET status='LEFT' WHERE membership_id=%s", (member,))

    return client, cleanup


def test_company_admin_and_owner_can_use_reports(database, tmp_path, report):  # noqa: F811
    # 公司管理员职责（全公司）：能看列表
    company_admin = member_client(database, tmp_path, "COMPANY_ADMIN", name="锦鲤月报公司管理员")
    got = company_admin.get(URL)
    assert got.status_code == 200, got.text
    assert [item["month"] for item in _mine(got.json()["data"])] == ["1999-11", "1999-10"]
    # 公司超级管理员：不靠个人调整也能下载
    boss, cleanup = _company_owner(database, tmp_path)
    try:
        listed = boss.get(URL)
        assert listed.status_code == 200, listed.text
        assert listed.json()["data"]["can_download"] is True
        issued = _access(boss, report["asset"], "DOWNLOAD")
        assert issued.status_code == 200, issued.text
        lease = issued.json()["data"]
        assert boss.get(lease["url"], headers=lease["headers"]).content == PDF
    finally:
        cleanup()


def test_report_file_cannot_be_attached_to_records(database, report):  # noqa: F811
    """月报文件不能挂到生产记录上（免得经记录附件露出文件编号），与 AI 报告文件同样答 409。"""
    with pytest.raises(FarmError) as caught:
        PostgresFarmRepository(database).run(
            LOCAL_PROFILES["admin"], I["organization_id"],
            lambda tx: production.assert_asset(tx, report["asset"]),
        )
    assert caught.value.status == 409


def test_unfinished_row_of_earlier_month_reports_failed():
    """QUEUED / RUNNING：当前应出的月份报 PENDING，更早的月份（生成任务不会再做）报 FAILED。"""
    from datetime import date, datetime
    from zoneinfo import ZoneInfo

    from huahai_iot_farm.koi_monthly_api import _current_month, _item

    def state(month, raw, now):
        row = {"month": month, "state": raw, "asset_id": None, "generated_at": None}
        return _item(row, _current_month(now))["state"]

    now = datetime(2026, 12, 8, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert state(date(2026, 11, 1), "QUEUED", now) == "PENDING"
    assert state(date(2026, 11, 1), "RUNNING", now) == "PENDING"
    assert state(date(2026, 10, 1), "QUEUED", now) == "FAILED"
    assert state(date(2026, 10, 1), "RUNNING", now) == "FAILED"
    # 12 月 1 日 06:00 以前 11 月还没轮到：10 月照旧 PENDING，9 月 FAILED
    early = datetime(2026, 12, 1, 3, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert state(date(2026, 10, 1), "QUEUED", early) == "PENDING"
    assert state(date(2026, 9, 1), "QUEUED", early) == "FAILED"
