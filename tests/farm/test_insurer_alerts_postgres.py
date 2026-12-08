"""保险查看的预警接口（第 2 期 Task 3）：跨公司列表、单塘列表、单条详情。
只出水质类预警、只给白名单字段；曲线要同时开“读数”；别的塘或设备类的编号一律 404；已恢复的按游标翻页。
前提：本地专用测试库（已执行 070–074）。场景用 insurer_scene 的 ins。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from insurer_scene import grant, ins, leave_admin, platform, scene, second_insurer_client  # noqa: F401
from people_scene import PREFIX, error, owner
from test_insurers_070_postgres import _act_as, _save_grant

ALERT_KEYS = {
    "alert_id", "unit_id", "unit_name", "station_name", "organization_name",
    "metric_name", "unit", "severity", "condition", "handling", "display_state",
    "last_value", "peak_value", "opened_at", "recovered_at", "duration_minutes",
    "title", "place",  # 第 4 期：标题（水质 / 土壤 / 天气）、天气预警的“某某基地（全基地）”
    "kind", "unit_type",  # 终审：预警种类（WATER / WEATHER）和单元类型（POND / FIELD / 天气 null）
}
CLAIMER = "王认领人"


def alert(org, unit, *, kind="WATER", metric=41206, condition="ACTIVE", handling="NONE",
          claimed_by=None, opened_ago=timedelta(minutes=30), recovered=False):
    now = datetime.now(UTC)
    with owner() as c:
        c.execute("SELECT set_config('farm.organization_id',%s,false)", (str(org),))
        return str(c.execute(
            """INSERT INTO farm.alerts(organization_id,unit_id,station_id,kind,metric_code,severity,condition,
 handling,claimed_by,claimed_at,peak_value,last_value,threshold_text,opened_at,recovered_at,gateway_id)
 SELECT %s,u.unit_id,u.station_id,%s,%s,'WARNING',%s,%s,%s,%s,2.8,3.2,'低于 4 mg/L',%s,%s,%s
 FROM farm.production_units u WHERE u.unit_id=%s RETURNING alert_id""",
            (str(org), kind, metric if kind == "WATER" else None, condition, handling, claimed_by,
             now if claimed_by else None, now - opened_ago, now - timedelta(minutes=5) if recovered else None,
             uuid4() if kind == "DEVICE" else None, unit),
        ).fetchone()["alert_id"])


def other_company():
    """另一家养殖公司（一个基地一口塘），返回 (organization_id, unit_id)。"""
    org, station = uuid4(), uuid4()
    with owner() as c:
        c.execute(
            "INSERT INTO iot.organizations(organization_id,name) VALUES(%s,%s)", (org, "第二家" + org.hex[:6])
        )
        c.execute("UPDATE iot.organizations SET status='ACTIVE' WHERE organization_id=%s", (org,))
        c.execute(
            "INSERT INTO iot.stations(station_id,organization_id,station_code,name,station_type) "
            "VALUES(%s,%s,%s,'南岸基地','AQUACULTURE')",
            (station, org, "P2A-" + station.hex[:12]),
        )
        c.execute("UPDATE iot.stations SET status='ACTIVE' WHERE station_id=%s", (station,))
        group = c.execute(
            "INSERT INTO farm.management_groups(organization_id,station_id,name) VALUES(%s,%s,'南岸一组') "
            "RETURNING group_id",
            (org, station),
        ).fetchone()["group_id"]
        unit = c.execute(
            "INSERT INTO farm.production_units(organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,'POND','南岸1号塘') RETURNING unit_id",
            (org, station, group),
        ).fetchone()["unit_id"]
    return str(org), str(unit)


def get(ins, path, **params):  # noqa: F811
    return ins.client.get(PREFIX + path, params=params)


def test_alert_rows_are_whitelisted_and_water_only(ins):  # noqa: F811
    claimer = ins.s.person(CLAIMER)
    water = alert(ins.org, ins.pond_a, handling="CLAIMED", claimed_by=claimer)
    alert(ins.org, ins.pond_a, kind="DEVICE")
    grant(ins, [ins.pond_a], ["PROFILE", "ALERTS", "AI"])  # RISK

    for path in ("/insurer/alerts", f"/insurer/units/{ins.pond_a}/alerts"):
        r = get(ins, path, state="open")
        assert r.status_code == 200, r.text
        items = r.json()["data"]["items"]
        assert [i["alert_id"] for i in items] == [water]
        assert set(items[0]) == ALERT_KEYS
        assert (items[0]["kind"], items[0]["unit_type"]) == ("WATER", "POND")
        assert items[0]["organization_name"].startswith("第四期人员")
        for word in (CLAIMER, "threshold", "claimed", "低于 4 mg/L"):
            assert word not in r.text
    assert r.json()["data"]["available"] is True and r.json()["data"]["next_cursor"] is None


def test_alert_list_spans_companies_and_respects_category(ins):  # noqa: F811
    org2, pond2 = other_company()
    mine = alert(ins.org, ins.pond_a)
    alert(ins.org, ins.pond_b)
    there = alert(org2, pond2, opened_ago=timedelta(minutes=10))
    grant(ins, [ins.pond_a], ["PROFILE", "ALERTS"])
    grant(ins, [ins.pond_b], ["PROFILE", "READINGS"])  # 不含预警
    _grant_other(ins, org2, pond2)

    data = get(ins, "/insurer/alerts", state="open").json()["data"]
    assert [i["alert_id"] for i in data["items"]] == [there, mine]  # 新的在前
    assert data["more"] is False
    assert {i["organization_name"][:3] for i in data["items"]} == {"第二家", "第四期"}

    # 没有任何生效授权的保险人员：200 和空内容；不是保险人员：404
    empty = second_insurer_client(ins).get(PREFIX + "/insurer/alerts", params={"state": "open"})
    assert empty.status_code == 200 and empty.json()["data"] == {"items": [], "more": False}
    farmer = ins.farm.get(PREFIX + "/insurer/alerts", params={"state": "open"})
    assert error(farmer, 404) == "RESOURCE_NOT_FOUND"
    assert error(get(ins, "/insurer/alerts", state="bad"), 422) == "VALIDATION_FAILED"


def _grant_other(ins, org2, pond2):  # noqa: F811
    """grant() 写死 ins.org，这里给第二家公司加一条只含预警的授权。"""
    today = datetime.now(UTC).date()
    body = {
        "organization_id": org2, "scope": {"mode": "UNITS", "unit_ids": [pond2], "station_ids": []},
        "categories": ["PROFILE", "ALERTS"], "valid_from": (today - timedelta(days=1)).isoformat(),
        "valid_until": (today + timedelta(days=30)).isoformat(), "note": "保单 P-2",
    }
    with platform() as c:
        _act_as(c, ins.admin, ins.admin_session)
        _save_grant(c, ins.insurer["insurer_id"], body)
        leave_admin(c)


def test_alert_series_needs_readings(ins):  # noqa: F811
    water = alert(ins.org, ins.pond_a)
    grant(ins, [ins.pond_a], ["PROFILE", "ALERTS"])
    r = get(ins, f"/insurer/units/{ins.pond_a}/alerts/{water}")
    assert r.status_code == 200, r.text
    detail = r.json()["data"]
    assert detail["series"] is None
    assert set(detail) == ALERT_KEYS | {"series"}
    for word in ("logs", "deliveries", "suggestion", "threshold", "claimed"):
        assert word not in r.text

    grant(ins, [ins.pond_a], ["READINGS"])
    assert isinstance(get(ins, f"/insurer/units/{ins.pond_a}/alerts/{water}").json()["data"]["series"], list)


def test_alert_detail_of_other_unit_is_404(ins):  # noqa: F811
    other = alert(ins.org, ins.pond_b)
    device = alert(ins.org, ins.pond_a, kind="DEVICE")
    grant(ins, [ins.pond_a, ins.pond_b], ["PROFILE", "ALERTS"])
    for alert_id in (other, device, str(uuid4())):
        r = get(ins, f"/insurer/units/{ins.pond_a}/alerts/{alert_id}")
        assert error(r, 404) == "RESOURCE_NOT_FOUND"


def test_ended_alerts_paginate_with_cursor(ins):  # noqa: F811
    ids = {alert(ins.org, ins.pond_a, condition="RECOVERED", recovered=True,
                 opened_ago=timedelta(minutes=30 + n)) for n in range(51)}
    grant(ins, [ins.pond_a], ["PROFILE", "ALERTS"])
    path = f"/insurer/units/{ins.pond_a}/alerts"
    first = get(ins, path, state="ended").json()["data"]
    assert len(first["items"]) == 50 and first["next_cursor"]
    second = get(ins, path, state="ended", cursor=first["next_cursor"]).json()["data"]
    assert len(second["items"]) == 1 and second["next_cursor"] is None
    assert {i["alert_id"] for i in first["items"] + second["items"]} == ids
