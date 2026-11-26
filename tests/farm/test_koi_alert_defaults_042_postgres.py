"""锦鲤通道第 8 步：锦鲤默认预警线（接上探头自动开启一次）与水产养殖不变。

前提：本地专用测试库已执行 next/042；夹具把演练公司临时改成锦鲤，结束改回水产养殖。
公司默认值与其他用例共用：每条用例开始和结束都清空本公司默认值，下次读取时按当时的公司类型重新补。
"""

from decimal import Decimal

import pytest
from koi_fixtures import koi_company, owner, set_business_type  # noqa: F401
from test_farm_postgres import ORG_PATH, I, clients, command, database, unit  # noqa: F401

from huahai_iot_farm import alert_settings, koi_alerts
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import PostgresFarmRepository

KOI_DEFAULTS = {
    41201: (Decimal("4"), Decimal("30"), 15),
    41206: (Decimal("5"), None, 5),
    41202: (Decimal("6.5"), Decimal("9.0"), 15),
    41207: (None, Decimal("0.25"), 30),
    41208: (None, Decimal("0.25"), 30),
    41212: (None, Decimal("80"), 30),
    41213: (Decimal("200"), Decimal("500"), 30),
    41210: (None, Decimal("5000"), 30),
    41203: (None, Decimal("20"), 30),
    41209: (None, Decimal("20000"), 30),
}
# 005 里水产养殖的 5 条默认值（warn_low, warn_high, crit_low, crit_high, 持续分钟），一个字不改
AQUACULTURE_DEFAULTS = {
    41206: (Decimal("4"), None, Decimal("3"), None, 5),
    41201: (Decimal("15"), Decimal("32"), Decimal("12"), Decimal("34"), 15),
    41202: (Decimal("6.5"), Decimal("9.0"), Decimal("6.0"), Decimal("9.5"), 15),
    41207: (None, Decimal("0.5"), None, Decimal("1.0"), 30),
    41208: (None, Decimal("0.2"), None, Decimal("0.5"), 30),
}
# 水产养殖公司提醒设置里可选的指标：与 041 之前完全一致（锦鲤新编码 41212 / 41213 不出现）
AQUACULTURE_OPTIONS = [
    41101, 41102, 41103, 41104, 41105, 41107, 41108, 41111, 41112, 41115, 41116, 41117, 41118, 41119, 41120,
    41201, 41202, 41203, 41204, 41206, 41207, 41208, 41209, 41210, 41211,
    41301, 41302, 41303, 41304, 41307, 41308, 41309, 41311,
    42201, 42202, 42203, 42208, 42211, 42215, 42216,
    42301, 42302, 42304, 42305, 42306, 42310, 42312,
    42401, 42402, 42403, 42404, 42406, 42407, 42410, 42411,
]


def clear_defaults():
    with owner() as c:
        c.execute("DELETE FROM farm.alert_defaults WHERE organization_id=%s", (I["organization_id"],))


def grant_configure():
    """场长默认没有“改提醒设置”，测试里明确授予（与真实授权方式一致）。"""
    with owner() as c:
        membership = c.execute(
            "SELECT membership_id FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (I["organization_id"], LOCAL_PROFILES["admin"]),
        ).fetchone()[0]
        c.execute(
            "DELETE FROM farm.member_permission_overrides WHERE membership_id=%s "
            "AND permission_code='iot.alerts.configure'", (membership,),
        )
        c.execute(
            "INSERT INTO farm.member_permission_overrides(organization_id,membership_id,permission_code,"
            "allowed,updated_by) VALUES(%s,%s,'iot.alerts.configure',true,%s)",
            (I["organization_id"], membership, LOCAL_PROFILES["admin"]),
        )


@pytest.fixture
def fresh_defaults(clients):
    grant_configure()
    clear_defaults()
    yield
    clear_defaults()


def stored_defaults():
    with owner() as c:
        rows = c.execute(
            "SELECT metric_code,warn_low,warn_high,crit_low,crit_high,sustain_minutes FROM farm.alert_defaults "
            "WHERE organization_id=%s", (I["organization_id"],),
        ).fetchall()
    return {r[0]: r[1:] for r in rows}


def stored_items(unit_id):
    with owner() as c:
        rows = c.execute(
            "SELECT metric_code,enabled,warn_low,warn_high,crit_low,crit_high,sustain_minutes "
            "FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s", (I["organization_id"], unit_id),
        ).fetchall()
    return {r[0]: r[1:] for r in rows}


def run_admin(database, callback):
    return PostgresFarmRepository(database).run(LOCAL_PROFILES["admin"], I["organization_id"], callback)


def fake_readings(monkeypatch, unit_id, codes):
    """探头读数替身：这些指标各有一个已绑定、质量合格的读数。"""

    def latest(tx, unit_ids, wanted):
        return {
            (str(unit_id), code): [{"unit_id": unit_id, "metric_code": code, "value_text": "6",
                                    "observed_at": "2026-11-26T08:00:00+00:00", "quality": "GOOD",
                                    "collection_provenance": {"resolution_state": "RESOLVED"}}]
            for code in codes if code in wanted and str(unit_id) in {str(u) for u in unit_ids}
        }

    monkeypatch.setattr(alert_settings, "_latest_readings", latest)


def settings(client, unit_id):
    response = client.get(f"{ORG_PATH}/units/{unit_id}/alert-items")
    assert response.status_code == 200, response.text
    return response.json()["data"]


# ---------------------------------------------------------------- 默认值

def test_koi_company_gets_ten_warn_only_defaults(fresh_defaults, koi_company, clients):
    data = clients["admin"].get(ORG_PATH + "/alert-defaults").json()["data"]
    assert {i["metric_code"] for i in data["items"]} == set(KOI_DEFAULTS)
    stored = stored_defaults()
    assert {code: (row[0], row[1], row[4]) for code, row in stored.items()} == KOI_DEFAULTS
    assert all(row[2] is None and row[3] is None for row in stored.values())  # 不发短信：严重线全空
    codes = {o["code"] for o in data["metric_options"]}
    assert {41212, 41213} <= codes


def test_aquaculture_defaults_and_options_unchanged(fresh_defaults, clients):
    data = clients["admin"].get(ORG_PATH + "/alert-defaults").json()["data"]
    assert [i["metric_code"] for i in data["items"]] == [41206, 41201, 41202, 41207, 41208]
    assert stored_defaults() == AQUACULTURE_DEFAULTS
    assert [o["code"] for o in data["metric_options"]] == AQUACULTURE_OPTIONS
    unit_settings = settings(clients["admin"], unit(clients))
    assert [o["code"] for o in unit_settings["metric_options"]] == AQUACULTURE_OPTIONS
    assert {i["metric_code"] for i in unit_settings["items"]} == set(AQUACULTURE_DEFAULTS)
    # 水产养殖公司保存锦鲤新编码：按不支持的指标拒绝
    body = command(expected_version=data["version"], items=[
        {"metric_code": 41212, "enabled": True, "sustain_minutes": 30,
         "warn_low": None, "warn_high": "80", "crit_low": None, "crit_high": None}])
    refused = clients["admin"].put(ORG_PATH + "/alert-defaults", json=body)
    assert refused.status_code == 422 and refused.json()["error"]["reason_code"] == "UNKNOWN_METRIC"


def test_switching_aquaculture_to_koi_keeps_existing_defaults(fresh_defaults, clients):
    clients["admin"].get(ORG_PATH + "/alert-defaults")  # 水产养殖时补出 5 条
    set_business_type("KOI")
    try:
        data = clients["admin"].get(ORG_PATH + "/alert-defaults").json()["data"]
    finally:
        set_business_type("AQUACULTURE")
    assert [i["metric_code"] for i in data["items"]] == [41206, 41201, 41202, 41207, 41208]
    assert stored_defaults() == AQUACULTURE_DEFAULTS


# ---------------------------------------------------------------- 自动开启

def test_seed_enables_probe_metrics_once(fresh_defaults, koi_company, clients, database, monkeypatch):
    pond = unit(clients)
    fake_readings(monkeypatch, pond, [41201, 41206])
    try:
        assert run_admin(database, koi_alerts.seed_unit_items) == 2
        items = stored_items(pond)
        assert set(items) == {41201, 41206}
        assert all(row[0] is True and row[3] is None and row[4] is None for row in items.values())
        assert items[41206][1] == Decimal("5") and items[41206][5] == 5
        assert items[41201][1:3] == (Decimal("4"), Decimal("30"))
        assert run_admin(database, koi_alerts.seed_unit_items) == 0  # 再调一次不重复

        # 养殖场关掉溶解氧：不会被重新打开
        current = settings(clients["admin"], pond)
        body = [{"metric_code": i["metric_code"], "enabled": i["metric_code"] != 41206,
                 "sustain_minutes": i["sustain_minutes"],
                 **{k: i[k] for k in ("warn_low", "warn_high", "crit_low", "crit_high")}}
                for i in current["items"] if i["configured"]]
        saved = clients["admin"].put(f"{ORG_PATH}/units/{pond}/alert-items",
                                     json=command(expected_version=current["version"], items=body))
        assert saved.status_code == 200, saved.text
        assert run_admin(database, koi_alerts.seed_unit_items) == 0
        assert stored_items(pond)[41206][0] is False

        # 整塘保存时去掉溶解氧：同样不会再加回来
        current = settings(clients["admin"], pond)
        body = [{"metric_code": 41201, "enabled": True, "sustain_minutes": 15,
                 "warn_low": "4", "warn_high": "30", "crit_low": None, "crit_high": None}]
        saved = clients["admin"].put(f"{ORG_PATH}/units/{pond}/alert-items",
                                     json=command(expected_version=current["version"], items=body))
        assert saved.status_code == 200, saved.text
        assert run_admin(database, koi_alerts.seed_unit_items) == 0
        assert set(stored_items(pond)) == {41201}
    finally:
        with owner() as c:
            c.execute("DELETE FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s", (I["organization_id"], pond))


def test_seed_skips_metric_without_reading_and_respects_existing_rows(fresh_defaults, koi_company, clients, database,
                                                                       monkeypatch):
    pond = unit(clients)
    fake_readings(monkeypatch, pond, [41206, 41204])  # 41204 电导率不在默认清单
    with owner() as c:
        c.execute(
            "INSERT INTO farm.alert_items(organization_id,unit_id,metric_code,enabled,warn_low,sustain_minutes) "
            "VALUES(%s,%s,41206,false,3,5)", (I["organization_id"], pond),
        )
    try:
        assert run_admin(database, koi_alerts.seed_unit_items) == 0
        assert stored_items(pond) == {41206: (False, Decimal("3"), None, None, None, 5)}
    finally:
        with owner() as c:
            c.execute("DELETE FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s", (I["organization_id"], pond))


def test_switched_company_auto_enables_koi_values(fresh_defaults, clients, database, monkeypatch):
    """水产养殖改成锦鲤的公司：公司默认值还是水产养殖的 5 条，自动开启仍按锦鲤默认值开全部 10 个指标，
    公司默认值不动。"""
    clients["admin"].get(ORG_PATH + "/alert-defaults")  # 水产养殖时补出 5 条
    pond = unit(clients)
    fake_readings(monkeypatch, pond, list(KOI_DEFAULTS))
    set_business_type("KOI")
    try:
        assert run_admin(database, koi_alerts.seed_unit_items) == 10
        items = stored_items(pond)
        assert {code: (row[1], row[2], row[5]) for code, row in items.items()} == KOI_DEFAULTS
        assert all(row[0] is True and row[3] is None and row[4] is None for row in items.values())
        assert stored_defaults() == AQUACULTURE_DEFAULTS
    finally:
        set_business_type("AQUACULTURE")
        with owner() as c:
            c.execute("DELETE FROM farm.alert_items WHERE organization_id=%s AND unit_id=%s",
                      (I["organization_id"], pond))


def test_seed_aquaculture_returns_zero(fresh_defaults, clients, database, monkeypatch):
    pond = unit(clients)
    fake_readings(monkeypatch, pond, [41201, 41206])
    assert run_admin(database, koi_alerts.seed_unit_items) == 0
    assert stored_items(pond) == {}


def test_tables_are_company_bounded(database):
    with owner() as c:
        rows = c.execute(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE oid IN ('farm.koi_alert_seeded'::regclass, 'farm.koi_daily_summaries'::regclass)"
        ).fetchall()
        grants = c.execute(
            "SELECT table_name, string_agg(privilege_type, ',' ORDER BY privilege_type) "
            "FROM information_schema.role_table_grants WHERE grantee='huahai_farm_runtime' "
            "AND table_schema='farm' AND table_name IN ('koi_alert_seeded','koi_daily_summaries') GROUP BY 1"
        ).fetchall()
    assert sorted(rows) == [("koi_alert_seeded", True, True), ("koi_daily_summaries", True, True)]
    assert dict(grants) == {"koi_alert_seeded": "INSERT,SELECT", "koi_daily_summaries": "INSERT,SELECT"}


def test_runtime_task_scope_knows_koi_routine():
    with owner() as c:
        body = c.execute(
            "SELECT pg_get_functiondef('farm.runtime_task_scopes(text,uuid,uuid,integer)'::regprocedure)"
        ).fetchone()[0]
    assert "'koi-routine'" in body and "business_type" in body
